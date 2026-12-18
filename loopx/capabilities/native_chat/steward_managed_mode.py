"""Native identity preparation and managed Session admission in the Chat owner.

The typed conversation owner fixes identity and consent. Existing Goal creation
and configuration perform durable effects. No model, monitor, scheduler or
second Chat Session is created here. The ordinary local entry reuses the
existing worker and sandbox; private steward preparation remains distinct.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from pathlib import Path
import re
from typing import Any

from ...extensions.managed_delivery import authorized_continuation_reply_routes
from .turn_release import guard_submission, session_owner
from ...agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ...chat_store import _atomic_write_json, public_chat_turn
from ...control_plane.goals.activation import goal_is_stopped
from ...file_lock import exclusive_file_lock
from ...turn_identity import MANAGED_OPERATION_ID_RE
from .managed_worktree import observed_worktree, renew_binding, verified_worktree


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


class ManagedTaskValidationUnavailable(ValueError):
    """A native selection has no usable owner-declared independent validator."""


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
    "agy-cli": "oar",
    "pi": "oar",
    "opencode": "oar",
    "ark-managed-agent": "ark-managed-agent",
}


def managed_session_host_for_session(session: Mapping[str, Any]) -> str:
    """Resolve the managed Turn host for a local managed Agent session."""
    from ...chat.endpoint_catalog import OAR_MANAGED_UNRESTRICTED_AGENT_IDS

    agent_id = str(session.get("agent_id") or "")
    executor_id = str(session.get("executor_endpoint_id") or "")
    adapter_kind = str(session.get("adapter_kind") or "")
    if (
        agent_id in OAR_MANAGED_UNRESTRICTED_AGENT_IDS
        and executor_id == agent_id
        and adapter_kind == "oar_runtime"
    ):
        return "oar"
    if agent_id == "ark-managed-agent" and executor_id == "ark-managed-agent" and adapter_kind == "ark_managed_agent":
        return "ark-managed-agent"
    return "codex-app-server"


def prepare_managed_session_route(controller: Any, *, goal_id: str | None, executor: str, workspace: Path,
        channel_id: str, goal_instance_id: str | None, managed_agent_id: str | None,
        project_context: Any, steward_context: Any) -> dict[str, Any]:
    """Compose the existing Core route; unbound channels retain their old path."""
    from ...chat_manager import is_manager_channel
    route = {"goal_id": goal_id, "goal_instance_id": goal_instance_id, "channel_id": channel_id}
    if managed_agent_id is None:
        return route
    if (controller.closed.is_set() or project_context is not None or steward_context is not None
            or is_manager_channel(channel_id) or executor not in MANAGED_SESSION_EXECUTOR_HOSTS or goal_id is None):
        raise ValueError("registered managed Agents require a supported Goal managed host (codex, agy-cli, pi, opencode, or ark-managed-agent)")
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
    checkout = observed_worktree(controller.store, session) if "managed_worktree" in session else None
    if not registered or (registered != str(workspace.resolve()) and workspace.resolve() != checkout):
        raise ValueError("the original managed Agent workspace changed")
    identity = managed_session_identity(controller, goal_id=session["goal_id"], agent_id=session["managed_agent_id"], workspace=Path(registered))
    if (identity["goal_instance_id"] != session.get("goal_instance_id")
            or identity["channel_id"] != session.get("channel_id")
            or conversation_scope(session)["kind"] != "owner_goal"):
        raise ValueError("the original registered Agent Session identity changed")


class ManagedSessionTurn:
    """Thin local-owner entry to the existing Turn worker and task validator.

    No identity preparation, new Session, calendar or task policy lives here.
    Attached and provider-bound conversations retain their original owners.
    """
    def __init__(self, controller: Any) -> None:
        self.controller, self.store = controller, controller.store
        self.validation_basis: dict[str, Any] | None = None
        self.task_validator = None
        self.validation_unavailable = False
        self.allow_undeclared_progress = False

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
            "agent_id": agent_id, "workspace_path": session.get("managed_worktree", goal["workspace_path"])}
        return {"operation": "native_turn", "host": managed_session_host_for_session(session), "actor": actor,
            "turn_instance_id": "managed-session." + operation_id, "todo_id": todo_id,
            "work_kind": "native_turn", "validation_command": None}

    def admit(self, request: dict[str, Any], *, turn: dict[str, Any] | None = None,
              settlement_recovery: dict[str, Any] | None = None,
              selection_recovery: dict[str, Any] | None = None,
              frozen_contract_recovery: dict[str, Any] | None = None,
              repair: dict[str, Any] | None = None,
              progress_settlement: dict[str, Any] | None = None,
              continuation_retry: dict[str, Any] | None = None, maintain_worktree: bool = False) -> dict[str, Any]:
        from .conversation_bindings import ChatConversationBindings
        from .steward_commands import native_goal_source
        from .steward_turn import StewardTurnHost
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
        # A missing checkout permits only the typed restore preview, never normal delivery.
        restoring = repair is not None and "missing_worktree" in repair
        (checkout, renewal) = (None, None) if restoring else verified_worktree(self.store, session or {})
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
            **StewardTurnHost(self.controller).report_quota_basis(request),
            **StewardTurnHost(self.controller).report_timeout_basis(request),
            **StewardTurnHost(self.controller).monitor_restart_basis(request),
            "queued_turn_count": len(self.store.queued_turns(actor["session_id"]))})

        if maintain_worktree and renewal and checkout and session and session.get("continue_goal") is True:
            renew_binding(self.store, session, checkout, renewal)
        return result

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
    ) -> dict[str, Any]:
        from ...extensions.managed_delivery import JOINED_CHAT_WILDCARD_ROUTE

        if type(continue_goal) is not bool:
            raise ValueError("continue_goal must be a boolean")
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
            existing_routes = authorized_continuation_reply_routes(row)
            if continue_goal and (row.get("continue_goal") is not True or existing_routes != tuple(normalized_routes)):
                self.admit(self._request(session_id, agent_id, "continuation"))
            self.store.update_session(
                session_id,
                expected_updated_at=if_session_updated_at,
                continue_goal=continue_goal,
                continuation_reply_route=primary_route,
                continuation_reply_routes=stored_routes,
            )
            from .steward_monitor_pump import clear_steward_monitor_check_hints
            from .managed_goal_continuation import record_check
            clear_steward_monitor_check_hints(self.controller, session_id)
            record_check(self.controller, session_id, "checking" if continue_goal else "paused")
        return {
            "ok": True,
            "session_id": session_id,
            "managed_agent_id": agent_id,
            "continue_goal": continue_goal,
            "reply_route": primary_route,
            "reply_routes": list(normalized_routes) if continue_goal else [],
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
            # Codex starts ordinary managed messages with the read-only default.
            # Leased native tasks and steering have their own admission policy.
            if (session.get("adapter_kind") == "codex_app_server"
                    and session.get("session_mode") == "managed_runtime" and session.get("upstream_mode") == "chat"
                    and not session.get("loopx_tools") and not (session.get("loopx_mode") or {}).get("enabled")):
                result["message_read_only"] = True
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
            result["turn"] = public_chat_turn(self.store.turn_for_client(session_id, "managed." + operation_id))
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
            from ..managed_operator_config import inspect_session_managed_operators
            from .steward_commands import native_goal_source
            result["report"] = ManagedSessionReports(self.controller).health(session_id)
            task = SessionCalendarTasks(self.controller).health(session_id)
            if task.get("configured"):
                result["scheduled_task"] = task
            try:
                reg_path, rt_root = native_goal_source(self.controller, str(session.get("goal_id") or ""))
                op_view = inspect_session_managed_operators(
                    store=self.store,
                    registry_path=reg_path,
                    runtime_root=Path(rt_root),
                    session_id=session_id,
                    include_catalog=False,
                )
                result["managed_operators"] = {
                    "state": op_view["state"],
                    "configured": op_view["configured"],
                    "pending_next_turn": op_view["pending_next_turn"],
                    "effective": op_view["effective"],
                }
                result["launch_fingerprint"] = op_view["launch_fingerprint"]
            except (KeyError, OSError, ValueError, RuntimeError):
                pass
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
    def submit(self, session_id: str, *, agent_id: str, operation_id: str,
               if_session_updated_at: str | None = None,
               todo_id: str | None = None, monitor_deadline: str | None = None,
               report_window: dict[str, Any] | None = None,
               scheduled_window: dict[str, Any] | None = None,
               _automatic: bool = False, _creation_request: dict[str, Any] | None = None,
               _registered_watch: dict[str, Any] | None = None,
               _observed_activity_at: str | None = None,
               _idle_delegation: dict[str, str] | None = None,
               _advancement_choices: dict[str, str] | None = None) -> tuple[dict[str, Any], bool]:
        from ...attached_session import managed_session_goal_commit
        from .steward_commands import native_goal_source
        controller = self.controller
        with session_owner(controller, session_id), controller._session_adapter_lock(session_id):
            request = self._request(session_id, agent_id, operation_id, todo_id)
            if _automatic:
                row = self.store.load_session(session_id)
                if not row or row.get("continue_goal") is not True or row.get("active_turn_id") or self.store.queued_turns(session_id):
                    raise ValueError("the original managed Session is unavailable for automatic continuation")
                if _observed_activity_at is not None and _observed_activity_at != row.get("last_activity_at"):
                    raise ValueError("the managed conversation advanced during admission")
                if _idle_delegation is not None:
                    if todo_id or not operation_id.startswith("replan."):
                        raise ValueError("intake requires an unbound review")
                    request["idle_delegation"] = _idle_delegation
                if _registered_watch is not None:
                    request["registered_watch"] = _registered_watch
                if _advancement_choices is not None:
                    request["advancement_choices"] = _advancement_choices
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
                    expected_updated_at=if_session_updated_at,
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
        """Read the existing typed selected-work admission, without binding or effects.

        Preparation may require the native owner to claim a lease. Its final
        admission and launch guards still own execution after this observation.
        """
        from ...cli_commands.quota_context import live_admission_inputs
        from ...status import collect_status, AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK
        from ...control_plane.quota.live_decision import build_live_quota_should_run_decision
        from ...control_plane.scheduler.execution_context import scheduler_execution_context_for_turn
        from ...control_plane.work_items.action_selection_contract import decision_selection_admission
        from ...control_plane.goals.first_party_host_admission import capture_first_party_host_goal_ref
        from .steward_commands import native_goal_source
        actor = request["actor"]
        registry_path, root = native_goal_source(self.controller, actor["goal_id"])
        status = collect_status(registry_path=registry_path,
            runtime_root_override=str(root), limit=AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
            goal_id=actor["goal_id"], agent_lane_id=actor["agent_id"],
            available_capabilities=None, include_presentation_projections=False)
        decision = build_live_quota_should_run_decision(status,
            available_capabilities=None,
            include_scheduler_detail=False, codex_app_current_rrule=None,
            requested_action_todo_id=request["todo_id"], turn_instance_id=request["turn_instance_id"],
            workspace_path=Path(actor["workspace_path"]),
            goal_ref=capture_first_party_host_goal_ref(registry_path=registry_path,
                goal_id=actor["goal_id"]),
            scheduler_execution_context=scheduler_execution_context_for_turn(
                host=str(request.get("host") or "codex-app-server"), execution_mode="isolated-headless"),
            **live_admission_inputs(
                registry_path=registry_path, runtime_root=root, goal_id=actor["goal_id"], agent_id=actor["agent_id"],
            ),
        )
        return decision_selection_admission(decision, requested_todo_id=request["todo_id"]).admitted

    def _validation_source(
        self, request: dict[str, Any], todo_id: str, *, allow_observation: bool = False,
    ) -> dict[str, Any]:
        from ...control_plane.goals.acceptance import TaskValidationUnavailable, read_task_validation_source
        from .steward_commands import native_goal_source

        actor = request["actor"]
        registry_path, runtime_root = native_goal_source(self.controller, actor["goal_id"])
        try:
            return read_task_validation_source(registry_path=registry_path, runtime_root=runtime_root,
                goal_id=actor["goal_id"], agent_id=actor["agent_id"], todo_id=todo_id,
                workspace=Path(actor["workspace_path"]), allow_observation=allow_observation)
        except TaskValidationUnavailable as exc:
            raise ManagedTaskValidationUnavailable(str(exc)) from exc

    def prepare_validation(self, request: dict[str, Any], native_request: dict[str, Any], *,
                           _checked_work_identity: dict[str, str] | None = None) -> None:
        from ...control_plane.turn_driver.driver import selected_turn_todo, turn_host_lineage
        from ...control_plane.turn_driver.command_validation import build_loopx_turn_command_validator
        from ...control_plane.goals.acceptance import run_goal_acceptance_validation_effect
        # Dispatch can reuse its just-checked identity within this invocation;
        # direct callers still check the complete source through the same owner.
        if "work_contract" in native_request:
            selected = _checked_work_identity
            if selected is None:
                selected = turn_host_lineage(native_request)
        else:
            selected = selected_turn_todo(native_request.get("turn_envelope") or {})
        if not selected.get("todo_id"):
            raise ManagedTaskValidationUnavailable("select an existing native task with independent validation")
        self.validation_basis = self._validation_source(request, selected["todo_id"],
            allow_observation=request.get("work_kind") == "native_turn" and not request.get("creation_request"))
        if re.fullmatch(r"cadence_[a-f0-9]{64}", self.validation_basis.get("target_key") or "") and request.get("work_kind") != "scheduled_task":
            raise ValueError("the original calendar Task must execute through its scheduled Session admission")
        actor = request["actor"]
        workspace = Path(actor["workspace_path"])
        if self.validation_basis["plan"]["state"] == "unbound":
            # A read-only observation cannot authorize a material result.
            self.task_validator = None
            return
        validators = []
        for effect in self.validation_basis["plan"]["effects"]:
            if "criterion_id" not in effect:
                if not effect.get("validation_argv"):
                    raise ManagedTaskValidationUnavailable("the selected task requires its existing argv validation declaration")
                # Preserve raw typed model-result JSON on the command's stdin,
                # plus its existing receipt and optional reflection attestation.
                validators.append(build_loopx_turn_command_validator(effect["validation_argv"],
                    project=workspace, timeout_seconds=effect["validation_timeout_seconds"] or 20))
            else:
                def goal_check(_plan, _result, effect=effect):
                    receipt = run_goal_acceptance_validation_effect(effect=effect,
                        registry_path=self.controller.registry_path, goal_id=actor["goal_id"],
                        validation_workspace_path=workspace)
                    return {"status": "passed" if receipt["passed"] else "failed",
                        "validator_kind": "command", "summary": receipt.get("summary") or
                            ("independent Goal acceptance check passed" if receipt["passed"] else
                             "independent Goal acceptance check failed"),
                        "exit_code": receipt["exit_code"],
                        **({"recovery_kind": "repair_required"} if not receipt["passed"] else {})}
                validators.append(goal_check)

        def validate_checks(plan, result):
            receipts = [check(plan, result) for check in validators]
            if len(receipts) == 1:
                return receipts[0]
            failed = next((row for row in receipts if row["status"] != "passed"), None)
            # Keep the existing receipt contract and the caller's optional
            # reflection attestation. Every required check has executed.
            return failed or {**receipts[-1], "summary": f"{len(receipts)} independent task checks passed"}

        self.task_validator = validate_checks

    @property
    def observing_undeclared_task(self) -> bool:
        return bool(self.validation_basis and self.validation_basis["plan"].get("reason") == "no_declaration")

    def recheck_observation(self, request: dict[str, Any]) -> None:
        basis = self.validation_basis
        if basis is None:
            raise ValueError("the observed original task or its acceptance changed")
        fresh = self._validation_source(request, basis["todo_id"], allow_observation=True)
        if not self.allow_undeclared_progress:
            if fresh != basis:
                raise ValueError("the observed original task or its acceptance changed")
            return
        # Write-authorized undeclared turns may update Todo lifecycle state directly
        # via LoopX CLI (aligned with `loopx quota`); still guard immutable task
        # identity and acceptance declaration fields against drift or tampering.
        immutable_keys = (
            "todo_id",
            "role",
            "text",
            "plan",
            "completion_validation_required",
            "completion_validation_sha256",
            "task_repository",
        )
        if any(fresh.get(key) != basis.get(key) for key in immutable_keys):
            raise ValueError("the observed original task or its acceptance changed")

    def validator(self, request: dict[str, Any], *, turn_id: str):
        """Execute the current owner-resolved Goal and required Todo checks.

        No browser or model argument may install a host validation command.
        Definition, work, claim and lifecycle must agree before and after the
        existing validators read the task's real artifact.
        """
        from ...control_plane.turn_driver.driver import (
            COMPLETE_TURN_PLAN_SCHEMA_VERSION, selected_turn_todo, turn_host_lineage,
        )

        def validate(plan, result):
            actor = request["actor"]
            # Model work is a reentry boundary. Recheck the complete source;
            # only an absent contract retains historical envelope decoding.
            selected = (turn_host_lineage(plan) if "work_contract" in plan or plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION
                        else selected_turn_todo(plan.get("turn_envelope") or {}))
            basis = self.validation_basis
            if not basis or basis["plan"]["todo_id"] != selected["todo_id"]:
                raise ValueError("the original task validation source was not captured before model work")
            if not self.task_validator:
                if not (self.observing_undeclared_task and self.allow_undeclared_progress):
                    raise ValueError("the original task validation source was not captured before model work")
                self.admit(request, turn=self.store.load_turn(actor["session_id"], turn_id))
                self.recheck_observation(request)
                result_kind = str(result.get("result_kind") or "")
                if result_kind == "validated_completion":
                    return {
                        "status": "failed",
                        "validator_kind": "undeclared_progress_boundary",
                        "summary": "undeclared task cannot settle validated_completion without independent completion validation",
                    }
                if result_kind in {"validated_progress", "replan_required", "repair_required"}:
                    return {
                        "status": "passed",
                        "validator_kind": "undeclared_progress_boundary",
                        "summary": "write-authorized undeclared task settled non-completion progress within approved Goal write scope",
                    }
                return {
                    "status": "failed",
                    "validator_kind": "undeclared_progress_boundary",
                    "summary": f"unsupported result_kind for undeclared task settlement: {result_kind}",
                }

            def current():
                self.admit(request, turn=self.store.load_turn(actor["session_id"], turn_id))
                fresh = self._validation_source(request, selected["todo_id"])
                if (fresh["plan"]["task_basis_sha256"] != basis["plan"]["task_basis_sha256"]
                        or fresh["plan"]["observation"]["basis_sha256"] != basis["plan"]["observation"]["basis_sha256"]):
                    raise ValueError("the selected task's validation source or work changed")

            current()
            receipt = self.task_validator(plan, result)
            current()
            return receipt

        return validate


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
