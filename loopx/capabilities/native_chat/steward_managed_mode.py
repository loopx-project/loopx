"""Native identity preparation and managed Session admission in the Chat owner.

The typed conversation owner fixes identity and consent. Existing Goal creation
and configuration perform durable effects. No model, monitor, scheduler or
second Chat Session is created here. The ordinary local entry reuses the
existing worker and sandbox; private steward preparation remains distinct.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import hashlib
from pathlib import Path
import re
from typing import Any

from ...extensions.managed_delivery import authorized_continuation_reply_routes
from .turn_release import guard_submission, session_owner
from ...agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ...chat.store import _atomic_write_json, public_chat_turn
from ...control_plane.goals.activation import goal_is_stopped
from ...control_plane.turn_driver.command_validation import CanonicalTurnTaskValidation
from ...file_lock import exclusive_file_lock
from ...turn_identity import MANAGED_OPERATION_ID_RE
from .managed_worktree import missing_checkout, observed_worktree, renew_binding, verified_worktree


def _registered_goal_identity(goal: dict[str, Any] | None) -> dict[str, Any] | None:
    if goal is None:
        return None
    return {"goal_id": goal["id"], "goal_instance_id": goal.get("goal_instance_id"),
            "workspace_path": str(Path(goal["repo"]).resolve()),
            "creation_operation_id": goal.get("creation_operation_id"),
            "registered_agents": registered_agent_ids_for_goal(goal)}


def _archive_entry_identity(entry: Path) -> tuple[set[str], set[str], set[str]]:
    """Inspect Goal identity tokens recorded inside an archived goal directory."""
    import json

    goal_ids: set[str] = set()
    instance_ids: set[str] = set()
    creation_ops: set[str] = set()

    def _record_mapping(obj: object) -> None:
        if not isinstance(obj, Mapping):
            return
        gid = obj.get("goal_id")
        if isinstance(gid, str) and gid:
            goal_ids.add(gid)
        inst = obj.get("goal_instance_id")
        if isinstance(inst, str) and inst:
            instance_ids.add(inst)
        op = obj.get("creation_operation_id")
        if isinstance(op, str) and op:
            creation_ops.add(op)

    for json_name in ("goal.json", "archive.json", "manifest.json", "lifecycle.json", "meta.json"):
        meta_path = entry / json_name
        if not meta_path.is_file():
            continue
        try:
            _record_mapping(json.loads(meta_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue

    for jsonl_name in ("closeout-ledger.jsonl", "rollout-event-log.jsonl"):
        log_path = entry / jsonl_name
        if not log_path.is_file():
            continue
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as handle:
                for idx, raw_line in enumerate(handle):
                    if idx >= 64:
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        _record_mapping(json.loads(line))
                    except ValueError:
                        continue
        except OSError:
            continue

    return goal_ids, instance_ids, creation_ops


def _is_goal_archived(
    coord_root: Path,
    *,
    goal_id: str,
    goal_instance_id: Any,
    creation_operation_id: str,
) -> bool:
    """Return True when archived-goals holds an archive matching this Goal identity/lifecycle."""
    archived_root = coord_root / "archived-goals"
    if not archived_root.is_dir():
        return False
    timestamped_re = re.compile(rf"^{re.escape(goal_id)}-\d{{8}}T\d{{6}}Z(?:-\d+)?$")
    try:
        entries = sorted(archived_root.iterdir(), key=lambda item: item.name)
    except OSError:
        return False
    for entry in entries:
        is_exact = entry.name == goal_id
        is_timestamped = entry.is_dir() and timestamped_re.fullmatch(entry.name) is not None
        if not (is_exact or is_timestamped):
            continue
        if not entry.is_dir():
            return True
        seen_goal_ids, seen_instance_ids, seen_creation_ops = _archive_entry_identity(entry)
        if seen_goal_ids and goal_id not in seen_goal_ids:
            continue
        if isinstance(goal_instance_id, str) and goal_instance_id and seen_instance_ids and goal_instance_id not in seen_instance_ids:
            continue
        if creation_operation_id and seen_creation_ops and creation_operation_id not in seen_creation_ops:
            continue
        return True
    return False


class StewardManagedMode:
    def __init__(self, controller: Any, bindings: Any) -> None:
        self.controller, self.bindings = controller, bindings
        self.store = controller.store

    def _session(self, binding_id: str, session_id: str | None) -> dict[str, Any]:
        if session_id is not None:
            session = self.store.load_session(session_id)
        else:
            binding = next((row for row in self.bindings.read()["bindings"]
                            if row["binding_id"] == binding_id), {})
            actor = binding.get("managed_actor") or {}
            if actor.get("session_id"):
                session = self.store.load_session(actor["session_id"])
            else:
                candidates = self.bindings.local_sessions(binding_id)
                candidates = [
                    row for row in candidates
                    if row.get("status") != "closed" and not (row.get("steward_context") or {}).get("topic_ref")
                ]
                channels = {row.get("channel_id") for row in candidates}
                if len(channels) != 1 or not candidates:
                    raise ValueError("select the original private steward conversation first")
                latest = max(candidates, key=lambda row: str(row.get("updated_at") or ""))
                session = self.store.load_session(latest["session_id"])
        if not session or (session.get("steward_context") or {}).get("binding_id") != binding_id:
            raise ValueError("the original steward Session is unavailable")
        return session

    def _workspace(self, session: dict[str, Any]) -> Path:
        # Inspect the already established manager workspace. Calling its
        # construction helper during preview would write AGENTS/skill files.
        parent = self.store.root / "manager-workspaces"
        path = parent / hashlib.sha256(session["channel_id"].encode()).hexdigest()[:24]
        if (parent.is_symlink() or path.is_symlink() or not path.is_dir()
                or not path.resolve().is_relative_to(self.store.root.resolve())):
            raise ValueError("the original private steward workspace is unavailable")
        return path.resolve()

    def _goal(self, goal_id: str) -> dict[str, Any] | None:
        return _registered_goal_identity(load_goal_from_registry(self.controller.registry_path, goal_id))

    def heal_disconnected_goal(
        self,
        binding_id: str,
        *,
        binding: Mapping[str, Any] | None = None,
    ) -> bool:
        """Restore a prepared steward-agent-* Goal if it vanished from the global registry."""
        import json
        from ...bootstrap import build_goal_entry
        from ...control_plane.projects.registry_codec import mutate_project_registry
        from ...control_plane.runtime.time import now_utc

        registry_path = getattr(self.controller, "registry_path", None)
        if not isinstance(registry_path, Path) or not registry_path.is_file():
            return False
        if binding is None:
            if self.bindings is None:
                return False
            binding = next(
                (row for row in self.bindings.read().get("bindings", []) if isinstance(row, Mapping) and row.get("binding_id") == binding_id),
                None,
            )
        if (
            not isinstance(binding, Mapping)
            or binding.get("enabled") is not True
            or binding.get("context_kind") != "steward"
            or binding.get("grant") != "portfolio_read"
        ):
            return False
        actor = binding.get("managed_actor")
        if not isinstance(actor, Mapping):
            return False
        goal_id = str(actor.get("goal_id") or "")
        agent_id = str(actor.get("agent_id") or "")
        session_id = str(actor.get("session_id") or "")
        source_ref = str(actor.get("source_ref") or "")
        creation_operation_id = str(actor.get("creation_operation_id") or "")
        if (
            not goal_id
            or goal_id != f"steward-agent-{binding_id}"
            or not agent_id
            or not session_id
            or not source_ref
            or creation_operation_id != f"steward-managed:{binding_id}:{source_ref}"
        ):
            return False
        if load_goal_from_registry(registry_path, goal_id) is not None:
            return False
        coord_root = getattr(self.controller, "coordination_runtime_root", None)
        if isinstance(coord_root, Path) and _is_goal_archived(
            coord_root,
            goal_id=goal_id,
            goal_instance_id=actor.get("goal_instance_id"),
            creation_operation_id=creation_operation_id,
        ):
            return False
        try:
            session = self._session(binding_id, session_id)
            workspace = self._workspace(session)
        except (OSError, ValueError):
            return False
        saved = session.get("steward_context")
        if (
            not isinstance(saved, Mapping)
            or session.get("status") == "closed"
            or session.get("goal_id") != "loopx-manager"
            or session.get("channel_id") != f"manager.external.native.{binding_id}.{source_ref}"
            or saved.get("source_ref") != source_ref
            or any(saved.get(key) != binding.get(key) for key in ("binding_id", "provider_ref", "operator_ref", "project_ref"))
        ):
            return False
        state_file = workspace / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        goal_sha = hashlib.sha256(goal_id.encode("utf-8")).hexdigest()
        provider_marker = coord_root / "authority" / f"provider-{goal_sha}.json" if isinstance(coord_root, Path) else None
        if not state_file.is_file() and (provider_marker is None or not provider_marker.is_file()):
            return False

        goal_entry = build_goal_entry(
            project=workspace,
            goal_id=goal_id,
            domain="personal-steward",
            role="primary",
            parent_goal_id=None,
            state_file=state_file,
            goal_doc=None,
            adapter_kind="generic_project_goal_v0",
            adapter_status="connected",
            next_probe=None,
            spawn_allowed=False,
            max_children=0,
            allowed_domains=[],
            write_scope=[],
            execution_profile=None,
            display_name="Steward monitoring",
        )
        goal_entry["creation_operation_id"] = creation_operation_id
        if actor.get("goal_instance_id") is not None:
            goal_entry["goal_instance_id"] = actor.get("goal_instance_id")
        coordination = goal_entry.setdefault("coordination", {})
        coordination["registered_agents"] = [agent_id]
        coordination["agent_model"] = "peer_v1"
        if provider_marker is not None and provider_marker.is_file():
            try:
                marker_data = json.loads(provider_marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                marker_data = None
            if isinstance(marker_data, Mapping) and marker_data.get("provider") == "sqlite":
                coordination["storage_target"] = {
                    "schema_version": "loopx_new_goal_storage_target_v1",
                    "provider": "sqlite",
                    "handoff_mode": "hard_lease",
                }
        if isinstance(coord_root, Path):
            cadence_path = coord_root / "goals" / goal_id / "periodic_reports" / "cadence.json"
            if cadence_path.is_file():
                try:
                    cadence_data = json.loads(cadence_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    cadence_data = None
                window = cadence_data.get("window") if isinstance(cadence_data, Mapping) else None
                schedule = window.get("schedule") if isinstance(window, Mapping) else None
                if isinstance(schedule, Mapping) and schedule.get("schedule_id"):
                    goal_entry["control_plane"] = {
                        "periodic_report": {
                            "enabled": True,
                            "profile_preset": "portfolio-progress",
                            "route_ref": f"steward-private:{binding_id}:{source_ref}",
                            "timezone": str(schedule.get("timezone") or "UTC"),
                            "schedule": dict(schedule),
                        }
                    }

        def _restore_goal(payload: dict[str, Any]) -> bool:
            goals = payload.setdefault("goals", [])
            if not isinstance(goals, list):
                return False
            if any(isinstance(row, Mapping) and row.get("id") == goal_id for row in goals):
                return False
            goals.append(goal_entry)
            payload["updated_at"] = now_utc().isoformat(timespec="seconds")
            return True

        return bool(
            mutate_project_registry(
                registry_path,
                operation=f"heal_disconnected_steward_goal_{binding_id}",
                reducer=_restore_goal,
            )
        )

    def prepare(self, binding_id: str, *, session_id: str | None = None,
                expected_plan_id: str | None = None, execute: bool = False) -> dict[str, Any]:
        session = self._session(binding_id, session_id)
        saved = session["steward_context"]
        # The local owner is a real web origin, not a fabricated provider event.
        observed = self.bindings.resolve(binding_id=binding_id, session=session,
            include_observation=True, origin="web", source_ref=saved["source_ref"],
            sender_ref=saved["operator_ref"], private_human_message=False, session_context=saved)
        with self.controller.lock, exclusive_file_lock(self.bindings.path, operation="prepare_native_steward"):
            current = self.bindings.read()
            binding = next((row for row in current["bindings"] if row["binding_id"] == binding_id), None)
            if binding != observed["binding"]:
                raise ValueError("the original conversation grant changed before preparation")
            session = self._session(binding_id, session["session_id"])
            workspace = self._workspace(session)
            goal_id = f"steward-agent-{binding_id}"
            params = {"binding": binding, "binding_revision": current["revision"], "session": session,
                "observation": observed["observation"], "workspace_path": str(workspace),
                "queued_turn_count": len(self.store.queued_turns(session["session_id"])),
                "runtime_profile": {key: session.get(key) for key in
                    ("manager_runtime_profile", "manager_runtime_sandbox", "manager_runtime_standing_grant")},
                "goal": self._goal(goal_id)}
            plan = self.bindings._core("collaboration.steward.managed_mode.plan", params)
            if not execute:
                return {"ok": True, "applied": False, "plan": plan}
            # Lost-response recovery reads the exact native lifetime/reference;
            # it never creates another Goal or reuses an unrelated existing one.
            if plan["already_prepared"]:
                return {"ok": True, "applied": True, "idempotent": True, "plan": plan,
                        "actor": binding["managed_actor"], "scheduling_enabled": False}
            if expected_plan_id != plan["plan_id"]:
                raise ValueError("review the current steward preparation preview before applying")
            from ...bootstrap import bootstrap_project
            from ...configure_goal import configure_goal
            from ...control_plane.coordination.new_goal_storage_transport import initialize_goal_storage_target

            if params["goal"] is None:
                created = bootstrap_project(project=workspace, registry_path=self.controller.registry_path,
                    runtime_root=self.controller.coordination_runtime_root, goal_id=goal_id,
                    objective="Maintain the original private steward's authorized monitors and periodic reports; preserve original requests, scope and delivery evidence.",
                    domain="personal-steward", role="primary", parent_goal_id=None, state_file=None,
                    goal_doc=None, adapter_kind="generic_project_goal_v0", adapter_status="connected",
                    next_probe=None, spawn_allowed=False, max_children=0, allowed_domains=[], write_scope=[],
                    preserve_todos=True, display_name="Steward monitoring", force=False, dry_run=False,
                    sync_global=False, creation_operation_id=plan["creation_operation_id"])
                if not created.get("ok"):
                    raise ValueError("native steward Goal creation did not complete")
            else:
                # Native creation can publish registration before initializing
                # storage. Its existing owner recovers that same creation;
                # bootstrap itself correctly rejects every registered id.
                goal = load_goal_from_registry(self.controller.registry_path, goal_id)
                initialize_goal_storage_target(self.controller.coordination_runtime_root, goal,
                                               registry_path=self.controller.registry_path)
            configure_goal(registry_path=self.controller.registry_path, goal_id=goal_id,
                           registered_agents=[plan["agent_id"]], execute=True)
            # A queued user request wins this idle boundary. Preserve the
            # native creation receipt for recovery; do not publish a new host.
            session = self._session(binding_id, session["session_id"])
            if self._workspace(session) != workspace:
                raise ValueError("the original private steward workspace changed")
            result = self.bindings._core("collaboration.conversation.binding", {
                **params, "current": current, "expected_revision": current["revision"],
                "operation": "bind_managed_actor", "binding_id": binding_id,
                "observation": self.bindings.observe(binding["transport_ref"]),
                "session": session, "queued_turn_count": len(self.store.queued_turns(session["session_id"])),
                "goal": self._goal(goal_id)})
            if result["changed"]:
                _atomic_write_json(self.bindings.path, result["state"])
            readback = self.bindings.read()
            if readback != result["state"]:
                raise OSError("managed steward identity publication did not verify")
            actor = next(row["managed_actor"] for row in readback["bindings"] if row["binding_id"] == binding_id)
            return {"ok": True, "applied": True, "idempotent": False, "plan": plan, "actor": actor,
                    "scheduling_enabled": False, "model_invoked": False}

    def health(self, binding_id: str) -> dict[str, Any]:
        """Metadata projection only; it neither verifies grants nor enables work."""
        try:
            binding = next(row for row in self.bindings.read()["bindings"] if row["binding_id"] == binding_id)
            actor = binding.get("managed_actor")
            if actor is None:
                return {"available": True, "prepared": False, "scheduling_enabled": False}
            goal = self._goal(actor["goal_id"])
            session = self._session(binding_id, actor["session_id"])
            if (not goal or goal["goal_instance_id"] != actor["goal_instance_id"]
                    or goal["creation_operation_id"] != actor["creation_operation_id"]
                    or actor["agent_id"] not in goal["registered_agents"]
                    or session.get("status") == "closed"
                    or goal["workspace_path"] != str(self._workspace(session))):
                raise ValueError("native steward identity unavailable")
            from .steward_monitor import StewardMonitor
            from .steward_monitor_config import authorized_goals_for_steward_presets
            from ...control_plane.scheduler.monitor_todo import monitor_cadence_delta
            monitor_svc = StewardMonitor(self.controller)
            todos = monitor_svc.todos(actor)
            monitor = monitor_svc.current(actor, todos=todos)
            authorized_goals = authorized_goals_for_steward_presets(
                self.controller, session=session, actor_goal_id=actor["goal_id"]
            )
            presets_projection = self.bindings._core(
                "collaboration.steward.monitor.presets.project",
                {"actor": actor, "todos": todos, "authorized_goals": authorized_goals},
            )
            presets = presets_projection.get("presets", []) if isinstance(presets_projection, Mapping) else []
            native_goal = load_goal_from_registry(self.controller.registry_path, actor["goal_id"])
            active = bool(native_goal and native_goal.get("status") == "active" and not goal_is_stopped(native_goal))
            cadence = monitor_cadence_delta(monitor.get("cadence")) if monitor else None
            any_preset_open = any(isinstance(row, Mapping) and row.get("status") == "open" for row in presets)
            from .steward_reports import StewardReports
            return {"available": True, "prepared": True,
                    **(self.bindings._core("collaboration.steward.managed_mode.executor", {
                        "binding": binding, "session": session})
                       if binding["executor_endpoint_id"] != "codex" or session.get("agent_id") != "codex" else {}),
                    "scheduling_enabled": bool(active and ((monitor and monitor.get("status") == "open") or any_preset_open)),
                    "goal_active": active, "report": StewardReports(self.controller).health(binding_id),
                    "monitor": ({"todo_id": monitor["todo_id"], "status": monitor["status"],
                        "cadence_minutes": int(cadence.total_seconds() / 60) if cadence else None,
                        "next_due_at": monitor.get("next_due_at"), "last_checked_at": monitor.get("last_checked_at")}
                        if monitor else None),
                    "presets": presets,
                    "goal_id": actor["goal_id"], "agent_id": actor["agent_id"], "session_id": actor["session_id"]}
        except (KeyError, StopIteration, OSError, ValueError):
            return {"available": False, "error_code": "managed_steward_identity_unavailable"}


def managed_session_identity(controller: Any, *, goal_id: str, agent_id: str, workspace: Path,
                             session: dict[str, Any] | None = None) -> dict[str, Any]:
    if session and "managed_worktree" in session:
        if observed_worktree(controller.store, session) != workspace.resolve():
            raise ValueError("the original managed worktree changed")
        workspace = Path(session["managed_workspace_path"])
    return registered_managed_session_identity(registry_path=controller.registry_path,
        goal_id=goal_id, agent_id=agent_id, workspace=workspace, session=session)


def registered_managed_session_identity(*, registry_path: Path, goal_id: str, agent_id: str,
                                       session: dict[str, Any] | None = None,
                                       workspace: Path | None = None,
                                       opening_worktree: Mapping[str, Any] | None = None,
                                       handoff: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Observe existing registration; the typed owner admits the exact binding."""
    from .conversation_bindings import ChatConversationBindings
    native_goal = load_goal_from_registry(registry_path, goal_id)
    goal = _registered_goal_identity(native_goal)
    return ChatConversationBindings._core("collaboration.session.managed_identity", {
        "goal": goal,
        "goal_active": bool(native_goal and native_goal.get("status") == "active" and not goal_is_stopped(native_goal)),
        "managed_agent_id": agent_id, "workspace_path": str(workspace.resolve()) if workspace else (goal or {}).get("workspace_path"),
        **({"opening_worktree": opening_worktree} if opening_worktree is not None else {}),
        **({"handoff": handoff} if handoff is not None else {}),
        **({"session": session} if session is not None else {})})


MANAGED_SESSION_EXECUTOR_HOSTS: dict[str, str] = {
    "codex": "codex-app-server",
    "claude-code": "oar",
    "agy-cli": "oar",
    "pi": "oar",
    "opencode": "oar",
}


def managed_session_host_for_session(session: Mapping[str, Any]) -> str:
    """Resolve the managed Turn host for a local managed Agent session."""
    from ...chat.endpoint_catalog import MANAGED_UNRESTRICTED_OAR_AGENT_IDS

    agent_id = str(session.get("agent_id") or "")
    executor_id = str(session.get("executor_endpoint_id") or "")
    adapter_kind = str(session.get("adapter_kind") or "")
    if (
        agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
        and executor_id == agent_id
        and adapter_kind == "oar_runtime"
    ):
        return "oar"
    return "codex-app-server"


def prepare_managed_session_route(controller: Any, *, goal_id: str | None, executor: str, workspace: Path,
        channel_id: str, goal_instance_id: str | None, managed_agent_id: str | None,
        project_context: Any, steward_context: Any) -> dict[str, Any]:
    """Compose the existing Core route; unbound channels retain their old path."""
    from ...chat.manager import is_manager_channel
    route = {"goal_id": goal_id, "goal_instance_id": goal_instance_id, "channel_id": channel_id}
    if managed_agent_id is None:
        return route
    if (controller.closed.is_set() or project_context is not None or steward_context is not None
            or is_manager_channel(channel_id) or executor not in MANAGED_SESSION_EXECUTOR_HOSTS or goal_id is None):
        raise ValueError("registered managed Agents require a supported Goal managed host (codex, claude-code, agy-cli, pi, or opencode)")
    identity = managed_session_identity(controller, goal_id=goal_id, agent_id=managed_agent_id, workspace=workspace)
    if channel_id not in (f"goal.{goal_id}", identity["channel_id"]):
        raise ValueError("the managed Agent channel cannot be substituted")
    if goal_instance_id is not None and goal_instance_id != identity["goal_instance_id"]:
        raise ValueError("the original managed Agent Goal lifetime changed")
    return {**route, **identity, "session_mode": "managed_runtime", "managed_workspace_path": str(workspace.resolve())}


def require_managed_agent_session(controller: Any, session: dict[str, Any], workspace: Path) -> None:
    """Reobserve registration before Core admission, resume or host recovery."""
    if session.get("managed_agent_id") is None:
        return
    from ...control_plane.collaboration import conversation_scope
    registered = session.get("managed_workspace_path")
    if not registered or (registered != str(workspace.resolve())
                          and workspace.resolve() != observed_worktree(controller.store, session)):
        raise ValueError("the original managed Agent workspace changed")
    identity = managed_session_identity(controller, goal_id=session["goal_id"], agent_id=session["managed_agent_id"], workspace=Path(registered))
    if (identity["goal_instance_id"] != session.get("goal_instance_id")
            or identity["channel_id"] != session.get("channel_id")
            or conversation_scope(session)["kind"] != "owner_goal"):
        raise ValueError("the original registered Agent Session identity changed")


class ManagedContinuationPaused(ValueError):
    """The owner paused continuation before automatic submission acquired the lock."""


class ManagedSessionTurn:
    """Thin local-owner entry to the existing Turn worker and task validator.

    No identity preparation, new Session, calendar or task policy lives here.
    Attached and provider-bound conversations retain their original owners.
    """
    def __init__(self, controller: Any) -> None:
        self.controller, self.store = controller, controller.store
        self._core_validation: CanonicalTurnTaskValidation | None = None
        self._wake_id: str | None = None
        self.validation_unavailable = False

    def _request(self, session_id: str, agent_id: str, operation_id: str,
                 todo_id: str | None = None) -> dict[str, Any]:
        if not MANAGED_OPERATION_ID_RE.fullmatch(operation_id):
            raise ValueError("operation_id must be a bounded public token")
        session = self.store.load_session(session_id)
        if not session:
            raise KeyError("chat session was not found")
        goal = StewardManagedMode(self.controller, None)._goal(session.get("goal_id"))
        if not goal:
            raise ValueError("the original registered Goal is unavailable")
        actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": session["goal_id"],
            "goal_instance_id": session.get("goal_instance_id"), "session_id": session_id,
            "agent_id": agent_id, "workspace_path": (goal["workspace_path"] if missing_checkout(self.store, session)
                else session.get("managed_worktree", goal["workspace_path"]))}
        return {"operation": "native_turn", "host": managed_session_host_for_session(session), "actor": actor,
            "turn_instance_id": "managed-session." + operation_id, "todo_id": todo_id,
            "work_kind": "native_turn", "validation_command": None}

    def admit(self, request: dict[str, Any], *, turn: dict[str, Any] | None = None,
              settlement_recovery: dict[str, Any] | None = None,
              selection_recovery: dict[str, Any] | None = None,
              frozen_contract_recovery: dict[str, Any] | None = None,
              repair: dict[str, Any] | None = None,
              progress_settlement: dict[str, Any] | None = None,
              continuation_retry: dict[str, Any] | None = None, maintain_worktree: bool = False,
              returning: bool = False) -> dict[str, Any]:
        from .conversation_bindings import ChatConversationBindings
        from .steward_commands import native_goal_source
        if self.controller.closed.is_set():
            raise ValueError("the original Chat host is stopped")
        actor = request["actor"]
        session = self.store.load_session(actor["session_id"])
        registry_path, runtime_root = native_goal_source(self.controller, actor["goal_id"])
        goal = load_goal_from_registry(registry_path, actor["goal_id"])
        monitor, report = None, {}
        if request.get("work_kind") == "monitor":
            from ...control_plane.todos.list_readback import list_goal_todos
            readback = list_goal_todos(registry_path=registry_path,
                runtime_root_arg=str(runtime_root),
                goal_id=actor["goal_id"], todo_id=request.get("todo_id"), role="agent")
            monitor = readback.get("todo")
        if "registered_watch" in request:
            from .managed_watch import watch_source
            from .steward_monitor import StewardMonitor
            matches = [item for item in StewardMonitor(self.controller).todos(actor)
                       if item.get("todo_id") == request.get("todo_id")]
            report["registered_watch"] = watch_source(matches[0], actor["agent_id"]) if len(matches) == 1 else None
        if request.get("work_kind") == "report":
            from .steward_reports import ManagedSessionReports
            from .steward_commands import native_agent_todos
            subscription, window = ManagedSessionReports(self.controller).current_window(actor["session_id"])
            report = {"report_subscription": subscription, "report_window": window,
                "report_todo": next((row for row in native_agent_todos(self.controller, actor)
                    if row["todo_id"] == request.get("todo_id")), None)}
        if request.get("work_kind") == "scheduled_task":
            from .session_calendar_tasks import SessionCalendarTasks
            report["scheduled_task"] = SessionCalendarTasks(self.controller).admission(request)
        creation = {}
        if "creation_request" in request:
            from .creation_queue import creation_request_facts
            retained = request["creation_request"]
            if not isinstance(retained, dict) or not isinstance(retained.get("creation_operation_id"), str):
                raise ValueError("the original creation request is unavailable")
            facts = creation_request_facts(self.controller, actor["session_id"],
                proposal_id=retained["creation_operation_id"])
            if facts is None:
                raise ValueError("the original creation request source is unavailable")
            creation = {"creation_proposal": facts["proposal"],
                "current_original_task": facts["current_original_task"]}
        checkout = renewal = None
        if not (repair and "missing_worktree" in repair):
            validation = self._core_validation if returning else None
            result_only = bool(validation and validation.observing_undeclared_task)
            if missing_checkout(self.store, session or {}, returning=result_only):
                from ...control_plane.quota.settlement_workspace_causality import build_delivery_workspace_causality
                from ...control_plane.todos.list_readback import list_goal_todos

                report["absent_checkout"] = session["managed_worktree"]
                if request.get("todo_id"):
                    task = list_goal_todos(registry_path=registry_path, runtime_root_arg=str(runtime_root),
                        goal_id=actor["goal_id"], todo_id=request["todo_id"], role="agent").get("todo")
                    report["workspace_contract"] = build_delivery_workspace_causality(task)
                    if result_only and validation:
                        report["returned_workspace_contract"] = build_delivery_workspace_causality(validation.validation_basis)
            else:
                checkout, renewal = verified_worktree(self.store, session or {})
        steward_recovery_basis: dict[str, Any] = {}
        if request.get("work_kind") in ("report", "monitor"):
            from .steward_turn import StewardTurnHost

            steward_host = StewardTurnHost(self.controller)
            if request.get("work_kind") == "report":
                steward_recovery_basis.update(steward_host.report_quota_basis(request))
                steward_recovery_basis.update(steward_host.report_timeout_basis(request))
            elif request.get("work_kind") == "monitor":
                steward_recovery_basis.update(steward_host.monitor_restart_basis(request))
        result = ChatConversationBindings._core("collaboration.session.managed_turn.admit", {
            "session": session, "request": request, "turn": turn,
            **({"observed_worktree": str(checkout)} if checkout else {}),
            **(repair or {}),
            **({"progress_settlement": progress_settlement} if progress_settlement is not None else {}),
            **({"continuation_retry": continuation_retry} if continuation_retry is not None else {}),
            "goal": _registered_goal_identity(goal),
            "goal_active": bool(goal and goal.get("status") == "active" and not goal_is_stopped(goal)),
            "monitor_todo": monitor, **report, **creation,
            **({"report_settlement_recovery": settlement_recovery} if settlement_recovery is not None else {}),
            **({"report_frozen_contract_recovery": frozen_contract_recovery} if frozen_contract_recovery is not None else {}),
            **({"report_selection_recovery": selection_recovery} if selection_recovery is not None else {}),
            **steward_recovery_basis,
            "queued_turn_count": len(self.store.queued_turns(actor["session_id"]))})

        if maintain_worktree and renewal and checkout and session and session.get("continue_goal") is True:
            renew_binding(self.store, session, checkout, renewal)
        return result

    @guard_submission
    def instruct(self, session_id: str, *, agent_id: str, operation_id: str, if_executor_id: str,
                 if_permission_mode: str, goal_instance_id: str | None, message: str,
                 attachments: list[dict[str, Any]], work_dir: Path, objective: str) -> tuple[dict[str, Any], bool]:
        """Send local owner input to this exact Loop without selecting or creating work."""
        request = self._request(session_id, agent_id, operation_id)
        request.update(work_kind="owner_instruction", executor_id=if_executor_id, permission_mode=if_permission_mode)
        if request["actor"]["goal_instance_id"] != goal_instance_id:
            raise ValueError("the Goal lifetime changed before sending the instruction")
        client_id = "managed.input." + operation_id
        original = self.store.load_session(session_id) or {}

        def validate(current: Mapping[str, object]) -> None:
            if (current.get("managed_agent_id") != agent_id or current.get("agent_id") != if_executor_id
                    or current.get("goal_instance_id") != goal_instance_id
                    or current.get("session_mode") != "managed_runtime"
                    or current.get("steward_context") is not None or current.get("project_context") is not None
                    or any(current.get(key) != original.get(key) for key in (
                        "goal_id", "managed_worktree", "managed_permission_mode", "executor_endpoint_id", "adapter_kind"))):
                raise ValueError("managed Session or permission changed before sending")
        if self.store.turn_for_client(session_id, client_id) is None:
            self.admit(request)
        turn, created = self.store.create_queued_turn(
            session_id, client_turn_id=client_id, origin="web", message=message, attachments=attachments,
            goal_instance_id=goal_instance_id, managed_instruction=request, validate_session=validate)
        if turn.get("status") == "queued":
            self.controller.resume_session_queue(session_id=session_id, work_dir=work_dir, objective=objective)
        return turn, created

    def execute_instruction(self, turn: dict[str, Any], session: dict[str, Any], adapter: Any,
                            event_sink: Any, policy: dict[str, Any]) -> dict[str, Any]:
        """Use the bound native executor, without starting the automatic work selector."""
        from contextlib import contextmanager, nullcontext
        from ...chat.oar_chat_adapter import OarChatAdapter
        from ...usage_goal import observe_goal_execution
        from .codex_adapter import CodexAppServerAdapter, CodexNetworkTaskGuard
        from .managed_handoff import delivered_context, previous_context

        sid, request = session["session_id"], turn["loopx_request"]
        codex = isinstance(adapter, CodexAppServerAdapter)
        if (not (codex or isinstance(adapter, OarChatAdapter))
                or request["host"] != ("codex-app-server" if codex else "oar")):
            raise ValueError("the original managed executor is unavailable")
        if not codex:
            from ...chat.oar_observation import managed_oar_binding_matches
            if not managed_oar_binding_matches(self.controller, session):
                raise ValueError("the original managed executor binding is unavailable")
        owner = adapter.session if codex else adapter
        prior = owner._launch_guard
        message = previous_context(self.store, session, adapter, turn["message"],
            lane="native_loopx", runtime_root=self.controller.coordination_runtime_root)

        @contextmanager
        def launch() -> Iterator[None]:
            with prior() if prior else nullcontext():
                current = self.store.load_turn(sid, turn["turn_id"])
                if (not current or current.get("message") != turn["message"]
                        or current.get("attachments") != turn.get("attachments")
                        or self.admit(request, turn=current).get("instruction_policy") != policy
                        or Path(owner.work_dir).resolve() != Path(request["actor"]["workspace_path"]).resolve()
                        or (codex and (not owner._managed_goal_read_default or owner.uses_oar_backend
                            or owner.thread_id != (self.store.load_session(sid) or {}).get("upstream_thread_id")))):
                    raise ValueError("the original Loop changed before dispatch")
                yield

        owner._launch_guard = (CodexNetworkTaskGuard(launch, owner, full_access=True)
                               if codex and policy["type"] == "dangerFullAccess" else launch)
        try:
            with observe_goal_execution(self.store.root.parent, session["goal_id"], host=session["agent_id"]):
                result = adapter.start_native_task_turn(message, event_sink, policy, attachments=turn.get("attachments"))
            delivered_context(adapter, lane="native_loopx")
            return result
        finally:
            owner._launch_guard = prior

    def prepare_continuation(self, session_id: str, *, agent_id: str) -> dict[str, Any]:
        """Check the receiver before the owner retires an old wake source."""
        from .managed_goal_continuation import check_continuation, continuation_status
        request = self._request(session_id, agent_id, "preview")
        self.admit(request)
        row = self.store.load_session(session_id)
        if not row or row.get("active_turn_id") or self.store.queued_turns(session_id):
            raise ValueError("the original managed conversation must be idle")
        check_continuation(self, request["actor"], authorized_continuation_reply_routes(row), session=row, enrolling=True)
        self.admit(self._request(session_id, agent_id, "preview"))
        return {"ok": True, "session_id": session_id, "managed_agent_id": agent_id,
                "can_guard_launch": True,
                "continuation": continuation_status(self.controller, self.store.load_session(session_id))}

    def _check_initial_launch(self, session_id: str, row: dict[str, Any], stamp: str) -> None:
        if (not stamp or row.get("updated_at") != stamp or row.get("continue_goal")
                or row.get("status") != "ready" or row.get("active_turn_id") or self.store.queued_turns(session_id)):
            raise ValueError("the original managed Session changed before launch")
        # Preparing a private checkout does not advance the Session timestamp.
        # Recheck the actual binding under the Session lock before the first wake.
        if managed_session_host_for_session(row) == "oar":
            from ...chat.oar_observation import managed_oar_binding_matches

            if not managed_oar_binding_matches(self.controller, row):
                raise ValueError("the managed OAR binding changed before launch")

    def configure_continuation(
        self,
        session_id: str,
        *,
        agent_id: str,
        continue_goal: bool,
        reply_route: str | None = None,
        reply_routes: Sequence[str] | None = None,
        if_session_updated_at: str | None = None,
        owner_wake: bool = False,
    ) -> dict[str, Any]:
        from ...extensions.managed_delivery import JOINED_CHAT_WILDCARD_ROUTE

        if type(continue_goal) is not bool:
            raise ValueError("continue_goal must be a boolean")
        if type(owner_wake) is not bool:
            raise ValueError("owner_wake must be a boolean")
        if owner_wake and not continue_goal:
            raise ValueError("owner_wake requires continue_goal=true")
        route_pattern = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"

        def _valid_route(candidate: object) -> bool:
            return isinstance(candidate, str) and (
                candidate == JOINED_CHAT_WILDCARD_ROUTE
                or bool(re.fullmatch(route_pattern, candidate))
            )

        normalized_routes: list[str] = []
        seen: set[str] = set()
        if reply_route is not None:
            if not _valid_route(reply_route) or not continue_goal:
                raise ValueError("reply_route requires an enabled continuation and an exact configured route key")
            seen.add(reply_route)
            normalized_routes.append(reply_route)
        if reply_routes is not None:
            if not isinstance(reply_routes, (list, tuple)):
                raise ValueError("reply_routes must be a list of configured route keys")
            for item in reply_routes:
                if not _valid_route(item) or not continue_goal:
                    raise ValueError("reply_routes requires an enabled continuation and exact configured route keys")
                if item not in seen:
                    seen.add(item)
                    normalized_routes.append(item)
        primary_route = normalized_routes[0] if continue_goal and normalized_routes else None
        stored_routes = list(normalized_routes) if continue_goal and normalized_routes else None
        with self.controller._session_adapter_lock(session_id):
            row = self.store.load_session(session_id)
            if not row or not agent_id or row.get("managed_agent_id") != agent_id:
                raise ValueError("the original managed Agent Session is required")
            # A pause or another writer during worktree preparation takes precedence
            # over the first wake. The store repeats the comparison after admission.
            if if_session_updated_at is not None:
                if not continue_goal or reply_route is not None or reply_routes is not None:
                    raise ValueError("invalid initial continuation request")
                self._check_initial_launch(session_id, row, if_session_updated_at)
            was_continuing = row.get("continue_goal") is True
            existing_routes = authorized_continuation_reply_routes(row)
            if continue_goal and (not was_continuing or existing_routes != tuple(normalized_routes)):
                self.admit(self._request(session_id, agent_id, "continuation"))
            self.store.update_session(
                session_id,
                expected_updated_at=if_session_updated_at,
                continue_goal=continue_goal,
                continuation_reply_route=primary_route,
                continuation_reply_routes=stored_routes,
            )
            from .pump_witness import _ensure_dict_cache
            from .steward_monitor_pump import clear_steward_monitor_check_hints
            from .managed_goal_continuation import record_check
            clear_steward_monitor_check_hints(self.controller, session_id)
            _ensure_dict_cache(self.controller, "_steward_monitor_idle_streak").pop(session_id, None)
            effective_owner_wake = continue_goal and (owner_wake or was_continuing)
            if effective_owner_wake:
                _ensure_dict_cache(self.controller, "_managed_owner_wake_sessions")[session_id] = True
            elif not continue_goal:
                _ensure_dict_cache(self.controller, "_managed_owner_wake_sessions").pop(session_id, None)
            record_check(self.controller, session_id, "checking" if continue_goal else "paused")
        if continue_goal and callable(notify := getattr(self.controller, "_steward_monitor_pump_notify", None)):
            notify()
        return {
            "ok": True,
            "session_id": session_id,
            "managed_agent_id": agent_id,
            "continue_goal": continue_goal,
            "reply_route": primary_route,
            "reply_routes": list(normalized_routes) if continue_goal else [],
            **({"owner_wake": True} if effective_owner_wake else {}),
        }

    def wake(self, session_id: str, *, agent_id: str) -> dict[str, Any]:
        """Thin owner_wake trigger: clear backoff hints and schedule one Core owner_wake tick."""
        from .managed_goal_continuation import continuation_status, record_check
        from .pump_witness import _ensure_dict_cache
        from .steward_monitor_pump import clear_steward_monitor_check_hints

        with self.controller._session_adapter_lock(session_id):
            row = self.store.load_session(session_id)
            if not row or not agent_id or row.get("managed_agent_id") != agent_id:
                raise ValueError("the original managed Agent Session is required")
            if row.get("status") == "closed":
                raise ValueError("the original managed Session is closed")
            if row.get("continue_goal") is not True:
                raise ValueError("owner_wake requires an enabled managed continuation")
            self.admit(self._request(session_id, agent_id, "owner-wake"))
            clear_steward_monitor_check_hints(self.controller, session_id)
            _ensure_dict_cache(self.controller, "_steward_monitor_idle_streak").pop(session_id, None)
            _ensure_dict_cache(self.controller, "_managed_owner_wake_sessions")[session_id] = True
            record_check(self.controller, session_id, "checking")
            latest = self.store.load_session(session_id)
        if callable(notify := getattr(self.controller, "_steward_monitor_pump_notify", None)):
            notify()
        return {
            "ok": True,
            "session_id": session_id,
            "managed_agent_id": agent_id,
            "continue_goal": True,
            "owner_wake": True,
            "continuation": continuation_status(self.controller, latest),
        }

    def inspect(self, session_id: str, *, agent_id: str | None = None,
                operation_id: str | None = None, include_calendar_task_sources: bool = False,
                include_original_task: bool = False) -> dict[str, Any]:
        session = self.store.load_session(session_id)
        if not session:
            raise KeyError("chat session was not found")
        goal = StewardManagedMode(self.controller, None)._goal(session.get("goal_id"))
        agents = goal["registered_agents"] if goal else []
        result: dict[str, Any] = {"ok": True, "session_id": session_id, "registered_agents": agents,
            "managed_agent_id": session.get("managed_agent_id"), "available": False, "turn": None}
        if session.get("managed_agent_id") and agent_id == session.get("managed_agent_id"):
            from .managed_goal_continuation import continuation_status
            result["can_prepare_continuation"] = True
            result["continue_goal"] = session.get("continue_goal") is True
            # Unlike a newly opened receiver, an explicit pause survives preparation and resume.
            result["continuation_paused"] = session.get("continue_goal") is False
            if result["continue_goal"]:
                routes = list(authorized_continuation_reply_routes(session))
                result.update(continuation=continuation_status(self.controller, session),
                              reply_route=routes[0] if routes else None, reply_routes=routes)
        if operation_id is not None:
            if not MANAGED_OPERATION_ID_RE.fullmatch(operation_id):
                raise ValueError("invalid operation identity")
            # Readback of an accepted/unknown request is not another execution.
            from .managed_history import wake_turn
            result["turn"] = public_chat_turn(self.store.turn_for_client(session_id, "managed." + operation_id)
                                              or wake_turn(self.store, session_id, operation_id))
        try:
            self.admit(self._request(session_id, agent_id or session.get("managed_agent_id") or "", "preview"))
            result["available"] = True
        except ValueError as exc:
            result["reason"] = str(exc)
        if include_original_task:
            if agent_id is not None and agent_id != session.get("managed_agent_id"):
                raise ValueError("select the original registered Agent for Task entry")
            result["task"] = self._original_task_entry(session_id)
        if session.get("managed_agent_id"):
            from .steward_reports import ManagedSessionReports
            from .session_calendar_tasks import SessionCalendarTasks
            result["report"] = ManagedSessionReports(self.controller).health(session_id)
            task = SessionCalendarTasks(self.controller).health(session_id)
            if task.get("configured"):
                result["scheduled_task"] = task
        if include_calendar_task_sources:
            if agent_id is not None and agent_id != session.get("managed_agent_id"):
                raise ValueError("select the original registered Agent for calendar Task sources")
            from .session_calendar_tasks import SessionCalendarTasks
            result["calendar_task_sources"] = SessionCalendarTasks(self.controller).source_options(session_id)
        return result

    def creation_request(self, session_id: str) -> dict[str, Any] | None:
        from .creation_queue import creation_request_facts, project_creation_request
        return project_creation_request(creation_request_facts(self.controller, session_id))

    def _original_task_entry(self, session_id: str) -> dict[str, Any]:
        """Observe the existing creation/validation owners without any effects.

        Native submit still rechecks current admission and every validation source.
        """
        from ...control_plane.effect_runtime import effect_runtime_result
        from ...control_plane.goals.acceptance import inspect_goal_acceptance

        session = self.store.load_session(session_id) or {}
        request = self._request(session_id, session.get("managed_agent_id") or "", "original-task-preview")
        actor = request["actor"]
        unavailable: dict[str, Any] = {"todo_id": None, "state": "unbound", "source": None,
            "canonical_done": False}
        try:
            creation = self.creation_request(session_id)
            if creation is not None:
                request = self._request(session_id, creation["agent_id"], creation["operation_id"], creation["todo_id"])
                request["creation_request"] = creation
                retained_turn = self.store.turn_for_client(session_id, "managed." + creation["operation_id"])
                unavailable.update(creation_request=creation, creation_turn=None)
                if retained_turn is not None and retained_turn.get("loopx_request") != request:
                    raise ValueError("the original creation operation belongs to another managed request")
                unavailable["creation_turn"] = retained_turn
            self.admit(request)
            from .steward_commands import native_goal_source
            registry_path, runtime_root = native_goal_source(self.controller, actor["goal_id"])
            basis = inspect_goal_acceptance(registry_path=registry_path,
                runtime_root=str(runtime_root), goal_id=actor["goal_id"],
                agent_id=actor["agent_id"], validation_workspace_path=Path(actor["workspace_path"]))
            selected = effect_runtime_result("goal.task.creation_selection", {"basis": basis})
            if selected["todo_id"] is None:
                return {**unavailable, "reason": selected["reason"]}
            todo_id = selected["todo_id"]
            unavailable["todo_id"] = todo_id
            request["todo_id"] = todo_id
            self.admit(request)
            source = self._validation_source(request, todo_id)
            plan = source["plan"]
            completion_turn = self._completed_task_turn(actor, source) if plan["canonical_done"] else None
            # Commands, pins and private declarations stay with the validation owner.
            self.admit(request)
            return {**{key: plan[key] for key in ("todo_id", "state", "source", "observation", "canonical_done")},
                **{key: unavailable[key] for key in ("creation_request", "creation_turn") if key in unavailable},
                **({"completion_turn": completion_turn} if completion_turn is not None else {})}
        except (OSError, ValueError, RuntimeError) as exc:
            reason = ("the original task source is temporarily unavailable" if isinstance(exc, OSError)
                else str(exc))
            return {**unavailable, "reason": reason}

    def _completed_task_turn(self, actor: dict[str, Any], source: dict[str, Any]) -> dict[str, Any] | None:
        completion_key = source.get("completion_turn_key")
        if not isinstance(completion_key, str) or not completion_key.startswith("managed-session."):
            return None
        operation = completion_key.removeprefix("managed-session.")
        if not MANAGED_OPERATION_ID_RE.fullmatch(operation):
            return None
        turn = self.store.turn_for_client(actor["session_id"], "managed." + operation)
        if not isinstance(turn, dict):
            return None
        saved = turn.get("loopx_request")
        if (turn.get("status") != "completed" or turn.get("origin") != "native_loopx"
                or turn.get("loopx_execution") is not True or not isinstance(saved, dict)
                or saved.get("operation") != "native_turn" or saved.get("work_kind") != "native_turn"
                or saved.get("actor") != actor or saved.get("todo_id") != source["todo_id"]
                or saved.get("turn_instance_id") != completion_key):
            return None
        return turn

    @guard_submission
    def advance(self, session_id: str, *, agent_id: str, operation_id: str) -> tuple[dict[str, Any], bool]:
        """An enrolled Loop receives a wake, with the same plan and slot as a timer tick."""
        from .managed_goal_continuation import advance_idle_session
        from .managed_history import wake_turn
        from .managed_worktree import admit_idle_request

        if not MANAGED_OPERATION_ID_RE.fullmatch(operation_id):
            raise ValueError("invalid operation identity")
        prior = wake_turn(self.store, session_id, operation_id)
        if prior:
            if prior["loopx_request"]["actor"]["agent_id"] != agent_id:
                raise ValueError("select the original managed Agent")
            return prior, False
        row = self.store.load_session(session_id) or {}
        if (row.get("continue_goal") is not True
                or self.store.turn_for_client(session_id, "managed." + operation_id)):
            return self.submit(session_id, agent_id=agent_id, operation_id=operation_id)
        request = admit_idle_request(self, session_id, agent_id)
        from .pump_witness import _ensure_dict_cache
        from .steward_monitor_pump import clear_steward_monitor_check_hints

        clear_steward_monitor_check_hints(self.controller, session_id)
        _ensure_dict_cache(self.controller, "_steward_monitor_idle_streak").pop(session_id, None)
        _ensure_dict_cache(self.controller, "_managed_owner_wake_sessions").pop(session_id, None)
        worker = ManagedSessionTurn(self.controller)
        worker._wake_id = operation_id
        turn = advance_idle_session(worker, request["actor"], owner_wake=True)
        if not turn:
            existing = wake_turn(self.store, session_id, operation_id)
            if existing:
                return existing, False
            raise ValueError("no eligible work for this managed Session")
        return turn, True

    @guard_submission
    def submit(self, session_id: str, *, agent_id: str, operation_id: str,
               if_session_updated_at: str | None = None,
               todo_id: str | None = None, monitor_deadline: str | None = None,
               report_window: dict[str, Any] | None = None,
               scheduled_window: dict[str, Any] | None = None,
               _automatic: bool = False, _creation_request: dict[str, Any] | None = None,
               _registered_watch: dict[str, Any] | None = None,
               _observed_activity_at: str | None = None,
               _idle_delegation: dict[str, str] | None = None,
               _held_frontier_bypass: dict[str, str] | None = None,
               _material_review_page_ref: str | None = None,
               _advancement_choices: dict[str, str] | None = None) -> tuple[dict[str, Any], bool]:
        from ...attached_session import managed_session_goal_commit
        from .steward_commands import native_goal_source
        controller = self.controller
        with session_owner(controller, session_id), controller._session_adapter_lock(session_id):
            request = self._request(session_id, agent_id, operation_id, todo_id)
            if self._wake_id:
                from .managed_history import wake_turn
                existing = wake_turn(self.store, session_id, self._wake_id)
                if existing:
                    return existing, False
            if _automatic:
                row = self.store.load_session(session_id)
                if not row or row.get("continue_goal") is not True or row.get("active_turn_id") or self.store.queued_turns(session_id):
                    refusal = ManagedContinuationPaused if row and row.get("continue_goal") is False else ValueError
                    raise refusal("the original managed Session is unavailable for automatic continuation")
                if _observed_activity_at is not None and _observed_activity_at != row.get("last_activity_at"):
                    raise ValueError("the managed conversation advanced during admission")
                if _idle_delegation is not None:
                    if todo_id or not operation_id.startswith("replan."):
                        raise ValueError("intake requires an unbound review")
                    request["idle_delegation"] = _idle_delegation
                if _held_frontier_bypass is not None:
                    if todo_id or not operation_id.startswith("replan."):
                        raise ValueError("held frontier bypass requires an unbound review")
                    request["held_frontier_bypass"] = _held_frontier_bypass
                if _registered_watch is not None:
                    request["registered_watch"] = _registered_watch
                if _advancement_choices is not None:
                    request["advancement_choices"] = _advancement_choices
            if _material_review_page_ref is not None:
                if not _automatic:
                    raise ValueError("only automatic continuation can submit an inbox review")
                request["material_review_page_ref"] = _material_review_page_ref
            if _creation_request is not None:
                request["creation_request"] = _creation_request
            if scheduled_window is not None:
                if report_window is not None or monitor_deadline is not None or not todo_id:
                    raise ValueError("a calendar task requires its original finite Todo")
                request.update(work_kind="scheduled_task", schedule_window_id=scheduled_window["window_id"],
                    schedule_subscription_revision=scheduled_window["subscription_revision"])
            if report_window is not None:
                if monitor_deadline is not None or not todo_id:
                    raise ValueError("a report requires its original finite generation Todo")
                request.update(work_kind="report", report_window_id=report_window["window_id"],
                    report_subscription_revision=report_window["subscription_revision"])
            if monitor_deadline is not None:
                if not todo_id:
                    raise ValueError("a native watch requires its original Todo")
                from .steward_commands import native_command
                retained = native_command(controller, ["task-lease", "inspect", "--goal-id", request["actor"]["goal_id"],
                    "--todo-id", todo_id]).get("lease")
                request.update(work_kind="monitor", monitor_deadline=monitor_deadline,
                    monitor_lease_version=retained["version"] if retained else 0)
            existing = self.store.turn_for_client(session_id, "managed." + operation_id)
            selection_recovery = None
            client_id = "managed." + operation_id
            if existing is not None:
                frozen = dict(existing.get("loopx_request") or {})
                if monitor_deadline is not None:
                    # The original attempt owns its captured lease generation.
                    request["monitor_lease_version"] = frozen.get("monitor_lease_version")
                if frozen != request:
                    raise ValueError("managed Turn request identity conflict; inspect the original operation")
                from .steward_turn import StewardTurnHost
                host = StewardTurnHost(controller)
                if report_window is not None:
                    from .steward_turn import report_turn
                    retained = report_turn(self.store, request["actor"], report_window)
                    if retained is not None and retained["turn_id"] != existing["turn_id"]:
                        return retained, False
                    recovery_request = host.report_quota_request(existing, report_window=report_window)
                    suffix = ".quota-recovery"
                    if recovery_request is None:
                        recovery_request = host.report_timeout_request(existing)
                        suffix = ".timeout-recovery"
                    if recovery_request is not None:
                        request = recovery_request
                        client_id += suffix
                        existing = None
                selection_recovery = host.report_selection_recovery(existing) if existing is not None and report_window is not None else None
                recovery = (host.monitor_restart_carrier(existing, client_id)
                    if existing is not None and monitor_deadline is not None else None)
                if recovery is not None:
                    if "turn" in recovery:
                        return recovery["turn"], False
                    request, client_id, existing = recovery["request"], recovery["client_id"], None
                    request["monitor_lease_version"] = retained["version"] if retained else 0
            if existing is not None:
                if selection_recovery is None:
                    return existing, False  # Failed/unknown work is never replayed.
                client_id += ".admission-retry"
                retry = self.store.turn_for_client(session_id, client_id)
                if retry is not None:
                    selection_recovery = StewardTurnHost(controller).report_selection_recovery(existing, probe_turn=retry)
                    if selection_recovery is None or "probe" not in selection_recovery:
                        return retry, False
                    client_id = "managed." + operation_id + ".admission-resume"
                    resumed = self.store.turn_for_client(session_id, client_id)
                    if resumed is not None:
                        return resumed, False
            # Already accepted operations above keep their original receipt on retry.
            if if_session_updated_at is not None:
                if _automatic or todo_id is not None or _creation_request is not None:
                    raise ValueError("invalid initial managed Turn request")
                self._check_initial_launch(session_id, self.store.load_session(session_id) or {}, if_session_updated_at)
            if _automatic and "managed_subscription" in row:
                # A cold account observer can lag Chat on startup. Avoid reserving
                # the one automatic operation while its owner cannot confirm it.
                # Adapter launch still checks the binding again under its own guard.
                from . import codex_context, managed_subscription

                home = codex_context.checked_session_home(controller.codex_home, row)
                managed_subscription.resolve_saved(controller.coordination_runtime_root, home, row)
            registry_path, _ = native_goal_source(controller, request["actor"]["goal_id"])
            commit = managed_session_goal_commit(store=self.store,
                registry_path=registry_path, session_id=session_id)
            with commit():
                admitted = self.admit(request, selection_recovery=selection_recovery)
                if _creation_request is not None:
                    self._validation_source(request, _creation_request["todo_id"])
                    if not self._creation_allowance(request):
                        raise ValueError("the original creation task has no current preparation admission")
                accepted = self.store.accept_managed_turn(session_id, client_turn_id=client_id,
                    expected_updated_at=if_session_updated_at, managed_wake_id=self._wake_id,
                    message="Advance the currently admitted native LoopX work.",
                    display_message="生成本期定时报告。" if report_window is not None else
                        "执行本期定时任务。" if scheduled_window is not None else
                        "检查当前 Goal 原生任务状态。" if monitor_deadline is not None else "推进一次 LoopX 任务。",
                    origin="native_loopx", loopx_execution=True, loopx_request=request,
                    automatic_continuation=(
                        _automatic if request["work_kind"] == "native_turn" and _creation_request is None else None
                    ))
            # The locked acceptance may find a peer's receipt after our initial lookup.
            if accepted.dispatch_required:
                self._dispatch_accepted_turn(accepted.turn, admitted)
            return accepted.turn, accepted.created

    def _dispatch_accepted_turn(self, turn: dict[str, Any], admitted: dict[str, Any]) -> None:
        session_id = turn["session_id"]
        request = turn.get("loopx_request") or {}
        if "creation_request" in request:
            from ...attached_session import managed_session_goal_commit
            with managed_session_goal_commit(store=self.store, registry_path=self.controller.registry_path,
                    session_id=session_id)():
                admitted = self.admit(request, turn=turn)
                self._validation_source(request, request["todo_id"])
                if not self._creation_allowance(request):
                    return  # Retain the accepted, unstarted operation for a fresh state signal.
        try:
            session = self.store.load_session(session_id)
            if admitted["observation_only"]:
                from .steward_monitor import StewardObservationAdapter
                adapter = StewardObservationAdapter(session.get("upstream_thread_id"))
            else:
                adapter = self.controller._ensure_adapter_locked(session,
                    work_dir=Path(admitted["workspace_path"]), objective="Advance this Goal's authorized work.",
                    accepted_turn_id=turn["turn_id"])
                adapter_work_dir = (
                    adapter.session.work_dir
                    if hasattr(adapter, "session") and hasattr(adapter.session, "work_dir")
                    else adapter.work_dir
                )
                if Path(adapter_work_dir).resolve() != Path(admitted["workspace_path"]).resolve():
                    raise ValueError("the original managed conversation workspace changed")
            self.controller._start_accepted_turn_worker(session_id=session_id, turn_id=turn["turn_id"],
                message=turn["message"], attachments=[], adapter=adapter, loopx_execution=True)
        except Exception as exc:
            self.controller._fail_queue_preparation(session_id, turn["turn_id"], exc)
            raise

    def consume_creation_request(self, creation: dict[str, Any]) -> bool:
        """Consume one saved request through the existing managed acceptance owner."""
        from ...attached_session import managed_session_goal_commit
        from ...control_plane.effect_runtime import effect_runtime_request_scope
        from .creation_queue import queued_turn_unstarted
        with effect_runtime_request_scope():
            session_id = creation["session_id"]
            request = self._request(session_id, creation["agent_id"], creation["operation_id"], creation["todo_id"])
            request["creation_request"] = creation
            with self.controller._session_adapter_lock(session_id):
                existing = self.store.turn_for_client(session_id, "managed." + creation["operation_id"])
                if existing is not None:
                    if existing.get("loopx_request") != request:
                        raise ValueError("the original creation operation belongs to another managed request")
                    if not queued_turn_unstarted(existing):
                        return False  # Unknown, failed and completed operations are never re-executed.
                    with managed_session_goal_commit(store=self.store, registry_path=self.controller.registry_path,
                            session_id=session_id)():
                        admitted = self.admit(request, turn=existing)
                        self._validation_source(request, creation["todo_id"])
                        if not self._creation_allowance(request):
                            return True
                    self._dispatch_accepted_turn(existing, admitted)
                    return True
                self.admit(request)
                self._validation_source(request, creation["todo_id"])
                if not self._creation_allowance(request):
                    return True
            self.submit(session_id, agent_id=creation["agent_id"], operation_id=creation["operation_id"],
                todo_id=creation["todo_id"], _creation_request=creation)
            return True

    def _creation_allowance(self, request: dict[str, Any]) -> bool:
        """Read the existing typed selected-work admission, without binding or effects."""
        from ...control_plane.work_items.action_selection_contract import decision_selection_admission
        from .managed_goal_continuation import _bound_continuation_decision

        actor = request["actor"]
        session = self.store.load_session(actor["session_id"]) or {}
        decision = _bound_continuation_decision(
            self.controller, actor=actor, session=session, todo_id=str(request["todo_id"]),
            turn_instance_id=str(request["turn_instance_id"]), allowed_reply_routes=(),
            include_goal_ref=True, host_override=str(request.get("host") or "codex-app-server"),
        )
        return bool(decision and decision_selection_admission(decision, requested_todo_id=request["todo_id"]).admitted)

    def _core_task_validation(self, request: dict[str, Any]) -> CanonicalTurnTaskValidation:
        from .steward_commands import native_goal_source

        actor = request["actor"]
        registry_path, runtime_root = native_goal_source(self.controller, actor["goal_id"])
        workspace = Path(actor["workspace_path"]).resolve()
        if (
            self._core_validation is None
            or self._core_validation.goal_id != actor["goal_id"]
            or self._core_validation.agent_id != actor["agent_id"]
            or self._core_validation.workspace != workspace
        ):
            self._core_validation = CanonicalTurnTaskValidation(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=actor["goal_id"],
                agent_id=actor["agent_id"],
                workspace=workspace,
            )
        return self._core_validation

    def _validation_source(
        self, request: dict[str, Any], todo_id: str, *, allow_observation: bool = False,
    ) -> dict[str, Any]:
        return self._core_task_validation(request).read_source(todo_id, allow_observation=allow_observation)

    def prepare_validation(self, request: dict[str, Any], native_request: dict[str, Any], *,
                           _checked_work_identity: dict[str, str] | None = None) -> CanonicalTurnTaskValidation:
        core = self._core_task_validation(request)
        core.prepare(
            native_request,
            allow_observation=request.get("work_kind") == "native_turn" and not request.get("creation_request"),
            checked_work_identity=_checked_work_identity,
            disallow_unscheduled_cadence=request.get("work_kind") != "scheduled_task",
        )
        return core

    def validator(
        self, request: dict[str, Any], *, turn_id: str,
        captured_material_page_state: Mapping[str, Any] | None = None,
    ):
        """Delegate postcondition, undeclared-progress, and work-lane checks to Core `turn_driver`."""
        from ...cli_commands.lark_inbox import verify_material_review_work_lane

        def recheck() -> None:
            turn = self.store.load_turn(request["actor"]["session_id"], turn_id)
            self.admit(request, turn=turn, returning=True)

        return self._core_task_validation(request).build_validator(
            recheck_admission=recheck,
            captured_material_page_state=captured_material_page_state,
            verify_work_lane=verify_material_review_work_lane if captured_material_page_state is not None else None,
        )


def _compact_managed_monitor_entry(
    row: Mapping[str, Any],
    *,
    signal_scope: Mapping[str, Any] | None,
    protected_paths: list[Path],
) -> dict[str, Any]:
    """Build a bounded, path-redacted summary row for one managed monitor Todo."""
    from ...chat import redact_local_paths

    raw_title = str(row.get("title") or row.get("text") or "").strip()
    entry: dict[str, Any] = {
        "todo_id": str(row["todo_id"]),
        "target_key": row.get("target_key"),
        "task_class": row.get("task_class"),
        "status": row.get("status"),
        "cadence": row.get("cadence"),
        "last_checked_at": row.get("last_checked_at"),
        "next_due_at": row.get("next_due_at"),
        "title": redact_local_paths(raw_title, protected_paths=protected_paths)[:240],
    }
    if row.get("unblocks_todo_id"):
        entry["unblocks_todo_id"] = row["unblocks_todo_id"]
    if isinstance(signal_scope, Mapping):
        entry["signal_scope"] = dict(signal_scope)
    return entry


def _monitor_followup_hold(
    controller: Any, actor: Mapping[str, Any], todo: Mapping[str, Any],
) -> dict[str, object] | None:
    """Expose a blocked original dispatch separately from the last successful poll."""
    from .steward_followup_reconcile import resolve_followup_journal_runtime_root, terminal_followup_outcome
    from .steward_monitor_turns import advancement_turn_id, resolve_advancement_attempt_id
    from .steward_turn_common import native_steward_client_id

    # Follow the same bounded chain as the pump. Do not enumerate the session
    # or inspect unrelated Turns, and never expose raw provider errors.
    cache: dict[str, Mapping[str, object] | None] = {}
    try:
        pending = resolve_advancement_attempt_id(
            controller.store, actor, advancement_turn_id(todo), cache=cache, controller=controller,
        )
        if pending is not None or not cache:
            return None
        token, turn = next(reversed(cache.items()))
        if (not turn or turn.get("error_code") != "server_restarted"
                or turn.get("client_turn_id") != native_steward_client_id(actor, token)):
            return None
        root, failed = resolve_followup_journal_runtime_root(controller, actor)
        if failed or root is None:
            return None
        result = terminal_followup_outcome(
            controller.store, actor, token, turn, runtime_root=root,
            pre_dispatch_zero_write=False, todo_id=str(todo["todo_id"]),
        )
    except (OSError, KeyError, TypeError, RuntimeError, ValueError):
        return None
    if result != "host_outcome_unknown":
        return None
    return {"todo_id": todo["todo_id"], "error_code": "server_restarted",
            "recovery_decision": {"action": "blocked", "reason": result}}


def bound_steward_managed_monitors(
    controller: Any, session: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Project the managed Steward's own monitor status and open monitor Todos read-only."""
    steward_context = session.get("steward_context")
    if not isinstance(steward_context, Mapping):
        return None
    binding_id = str(steward_context.get("binding_id") or "").strip()
    if not binding_id:
        return None
    project_contexts = getattr(controller, "project_contexts", None)
    bindings = getattr(project_contexts, "conversation_bindings", None) if project_contexts is not None else None
    if bindings is None:
        return None
    try:
        rows = bindings.read().get("bindings") or []
    except (OSError, ValueError, TypeError, KeyError):
        return None
    binding = next(
        (row for row in rows if isinstance(row, Mapping) and row.get("binding_id") == binding_id),
        None,
    )
    if binding is None:
        return None
    actor = binding.get("managed_actor")
    if not isinstance(actor, Mapping):
        return None
    goal_id = str(actor.get("goal_id") or "")
    agent_id = str(actor.get("agent_id") or "")
    try:
        health = StewardManagedMode(controller, bindings).health(binding_id)
    except (KeyError, OSError, ValueError, TypeError):
        health = {"available": False, "error_code": "managed_steward_identity_unavailable"}
    if not health.get("available"):
        return {
            "available": False,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "error_code": str(health.get("error_code") or "managed_steward_identity_unavailable"),
            "monitors": [],
        }

    from ...control_plane.runtime.time import chronology_key
    from .steward_monitor import FOLLOWUP_TARGET_PREFIX, StewardMonitor, read_steward_monitor_scope

    service = StewardMonitor(controller)
    try:
        raw_todos = service.todos(actor)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        raw_todos = []
    open_items = [
        row for row in raw_todos
        if isinstance(row, Mapping)
        and row.get("status") == "open"
        and (
            row.get("task_class") == "continuous_monitor"
            or (
                row.get("task_class") == "advancement_task"
                and str(row.get("target_key") or "").startswith(FOLLOWUP_TARGET_PREFIX)
            )
        )
    ]
    open_items.sort(
        key=lambda row: (
            0 if row.get("task_class") == "continuous_monitor" else 1,
            chronology_key(row.get("next_due_at")),
            str(row.get("todo_id") or ""),
        )
    )
    runtime_root = getattr(controller, "coordination_runtime_root", controller.store.root.parent)
    protected_paths: list[Path] = [Path(controller.store.root), Path(runtime_root)]
    followups = {
        row.get("target_key"): row for row in service.runnable_advancement_todos(actor, todos=raw_todos)
        if row.get("target_key") == FOLLOWUP_TARGET_PREFIX + str(row.get("unblocks_todo_id"))
    }
    monitors: list[dict[str, Any]] = []
    for row in open_items[:16]:
        target_key = row.get("target_key")
        signal_scope: Mapping[str, Any] | None = None
        if row.get("task_class") == "continuous_monitor" and isinstance(target_key, str) and target_key:
            try:
                signal_scope = read_steward_monitor_scope(runtime_root, goal_id, target_key)
            except (OSError, ValueError, TypeError):
                signal_scope = None
        entry = _compact_managed_monitor_entry(row, signal_scope=signal_scope, protected_paths=protected_paths)
        followup = followups.get(FOLLOWUP_TARGET_PREFIX + str(row["todo_id"]))
        if followup is not None:
            hold = _monitor_followup_hold(controller, actor, followup)
            if hold:
                entry["followup"] = hold
        monitors.append(entry)
    return {
        "available": True,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "goal_active": bool(health.get("goal_active")),
        "scheduling_enabled": bool(health.get("scheduling_enabled")),
        "monitor_count": len(monitors),
        "monitors": monitors,
    }
