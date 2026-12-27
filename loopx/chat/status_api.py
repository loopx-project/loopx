"""Loopback status route owned by the Chat HTTP surface."""

from __future__ import annotations

import errno
import json
import select
import socket
import subprocess
import threading
import zlib
from collections.abc import Callable
from functools import lru_cache
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..capabilities.native_chat.project_context import goal_runtime_root_override
from ..presentation.local_path_redaction import local_path_redactor, redact_local_paths
from .goal_subagent_api import goal_subagent_configuration_enabled
from .workspace_directory import workspace_goal_directory
from ..codex_app_thread_activity import (
    codex_delivery_expectations,
    codex_thread_observers,
)
from ..hosts.agy.thread_activity import (
    antigravity_delivery_expectations,
    antigravity_thread_observers,
)
from ..control_plane.agents.host_thread_activity import (
    attach_host_delivery_windows,
    attach_host_thread_activity,
)
from ..control_plane.effect_runtime import (
    EffectRuntimePermanentIOError,
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
    effect_runtime_request_scope,
)
from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from ..control_plane.runtime.public_safety import (
    public_safe_compact_text,
    validate_public_safe_value,
)
from ..control_plane.todos.contract import (
    TODO_STATUS_OPEN,
    TODO_TASK_CLASS_MONITOR,
    normalize_todo_status,
    todo_done_for_status,
)
from ..control_plane.work_items.task_graph import build_goal_task_map
from ..control_plane.projection_envelope_facts import seal_projection_envelope, source_fact
from ..control_plane.runtime.time import now_utc_iso
from ..feedback import validate_goal_id
from ..history import load_registry
from ..control_plane.projects.registry_codec import load_project_registry
from ..registry import registry_goals, resolve_state_file
from ..state_projection import build_active_state_structured_projection
from ..status import collect_status
from ..status_server import (
    DEFAULT_CONFIGURE_GOAL_APPLY_PATH,
    DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH,
    DEFAULT_EXTENSION_PRESENTATION_SURFACES_PATH,
    DEFAULT_EXTENSION_PROJECTION_PATH,
    DEFAULT_PERIODIC_REPORT_INDEX_PATH,
    DEFAULT_PERIODIC_REPORT_PROJECTION_PATH,
    DEFAULT_REVIEW_MATERIAL_PATH,
    DEFAULT_REWARD_APPEND_PATH,
    DEFAULT_REWARD_DRY_RUN_PATH,
    DEFAULT_SSH_HOSTS_PATH,
    StatusSurfaceRequestMixin,
    parse_goal_activation_filter,
)
from ..control_plane.todos.list_readback import list_goal_todos


def goal_read_runtime_root(server: Any, *, registry: dict[str, Any] | None = None) -> str | None:
    """Keep registry source routing; Chat storage is only an unbound fallback."""
    if registry is None:
        registry = _discovery_registry(server.registry_path)
    controller = getattr(server, "runtime_controller", None)
    root = getattr(controller, "coordination_runtime_root", None)
    fallback = root if root is not None else getattr(server, "runtime_root_override", None)
    return goal_runtime_root_override(registry, fallback)


def _goal_task_map(server: Any, goal_id: str) -> dict[str, Any] | None:
    runtime_root = goal_read_runtime_root(server)
    source_read_at = now_utc_iso()
    try:
        listed = list_goal_todos(
            registry_path=server.registry_path,
            goal_id=goal_id,
            runtime_root_arg=str(runtime_root) if runtime_root else None,
        )
    except (OSError, ValueError, LocalCoordinationAuthorityUnavailable):
        # An unreadable Todo source leaves the rest of the review usable.
        return None
    todos = [row for row in listed.get("todos") or [] if isinstance(row, dict)]
    return build_goal_task_map(
        goal_id=goal_id,
        todos=todos,
        source_truncated=int(listed.get("todo_count") or 0) > len(todos),
        public_safe_compact_text=public_safe_compact_text,
        normalize_todo_status=normalize_todo_status,
        todo_done_for_status=todo_done_for_status,
        todo_status_open=TODO_STATUS_OPEN,
        monitor_task_class=TODO_TASK_CLASS_MONITOR,
        source_read_at=source_read_at,
    )


def _discovery_registry(registry_path: Path) -> dict[str, Any]:
    """Read the registry for the workspace directory; a missing file is an empty workspace.

    A fresh install has no registry until the first Goal is created. Discovery
    reports that as zero registered Goals rather than a projection failure, so
    the home page can show its first-Goal state. Unreadable or incompatible
    registries still raise.
    """

    try:
        return load_project_registry(registry_path)
    except FileNotFoundError:
        return {}


def _redact_json_value(value: Any, *, protected_paths: list[Path]) -> Any:
    """Redact local paths per string/key without corrupting JSON escapes."""
    # Keys repeat across thousands of rows. Never share their values across
    # requests or protection scopes.
    redact = lru_cache(maxsize=512)(local_path_redactor(protected_paths))

    def visit(item: Any) -> Any:
        if isinstance(item, str):
            return redact(item)
        if isinstance(item, (list, tuple)):
            return [visit(child) for child in item]
        if isinstance(item, dict):
            return {
                (redact(key) if isinstance(key, str) else key): visit(child)
                for key, child in item.items()
            }
        return item

    return visit(value)


def _discovery_contract(registry_path: Path) -> dict[str, Any]:
    """The source facts a discovery read can state without opening runtime state.

    A fresh install has no registry until the first Goal is created. The full
    status reports that as a warning (allow_missing_registry); the directory
    states the same fact in the same words, so the first-Goal home can show why
    the workspace is empty. The caller redacts paths like every status response.
    """

    warnings: list[str] = []
    if not registry_path.exists():
        warnings.append(f"registry file does not exist: {registry_path}")
    return {
        "ok": True,
        "summary": {"errors": 0, "warnings": len(warnings), "checks": 0},
        "errors": [],
        "warnings": warnings,
        "checks": [],
    }


def _workspace_projection(options: dict[str, Any]) -> tuple[str | bytes | None, bool]:
    # Exceptions from providers may require keyword-only constructors or
    # contain local state. Pass only the refusal distinguished by this route.
    try:
        text = json.dumps(collect_status(**options), ensure_ascii=False, separators=(",", ":"))
        # Large pipe replies yield the interpreter lock on each partial read.
        # Compress in the isolated worker so a busy Chat process needs fewer
        # wakeups. The HTTP response and the typed refusal stay unchanged.
        if len(text) >= 64 * 1024:
            packed = zlib.compress(text.encode("utf-8", "surrogatepass"), level=1)
            if len(packed) < len(text):
                return packed, False
        return text, False
    except LocalCoordinationAuthorityUnavailable as exc:
        return None, exc.code == "canonical_authority_required"
    except Exception:
        return None, False


def _serve_workspace(pipe: Connection) -> None:
    from ..control_plane.runtime.run_index_source import workspace_history_sources

    workspace_history_sources.set({})
    with pipe:
        while True:
            try:
                options = pipe.recv()
            except EOFError:
                return
            pipe.send(_workspace_projection(options))


class WorkspaceStatusReader:
    """Keep history decoding off the Chat interpreter without caching results."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._workers: dict[Connection, BaseProcess] = {}
        self._idle: list[Connection] = []
        self._closed = False

    def _acquire(self) -> Connection:
        with self._lock:
            if self._closed:
                raise RuntimeError("Workspace reader closed")
            if self._idle:
                return self._idle.pop()
            # Permit a second fresh read after a stalled producer. Never
            # queue more history scans behind two blocked sources.
            if len(self._workers) >= 2:
                raise RuntimeError("Workspace readers busy")
            context = get_context("spawn")
            pipe, child = context.Pipe()
            process = context.Process(target=_serve_workspace, args=(child,), daemon=True)
            try:
                process.start()
            except BaseException:
                pipe.close()
                raise
            finally:
                child.close()
            self._workers[pipe] = process
            return pipe

    def __call__(self, **options: Any) -> dict[str, Any]:
        pipe = self._acquire()
        try:
            pipe.send(options)
            result, upgrade = pipe.recv()
        except BaseException:
            with self._lock:
                process = self._workers.pop(pipe, None)
            if process is not None:
                self._stop(pipe, process)
            raise
        with self._lock:
            if self._closed:
                raise RuntimeError("Workspace reader closed")
            self._idle.append(pipe)
        if upgrade:
            raise LocalCoordinationAuthorityUnavailable(
                "Storage upgrade required", code="canonical_authority_required", payload={},
            )
        if result is None:
            raise RuntimeError("Workspace projection failed")
        if isinstance(result, bytes):
            result = zlib.decompress(result).decode("utf-8", "surrogatepass")
        return json.loads(result)

    @staticmethod
    def _stop(pipe: Connection, process: BaseProcess) -> None:
        if process.is_alive():
            process.terminate()
        process.join()
        pipe.close()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            workers, self._workers = self._workers, {}
            self._idle.clear()
        for pipe, process in workers.items():
            self._stop(pipe, process)


_STATUS_SLOTS_LOCK = threading.Lock()


def _reader_connected(reader: socket.socket | None) -> bool:
    """Only detach on observed EOF or reset. Never consume pipelined requests."""
    if not isinstance(reader, socket.socket):
        return True
    if reader.fileno() < 0:
        return False
    try:
        # The handler owns the read side during collection. Leave socket
        # timeouts unchanged and treat unsupported transports as live.
        flags = getattr(socket, "MSG_DONTWAIT", 0)
        if not flags or reader.gettimeout() is not None:
            if not select.select([reader], [], [], 0)[0]:
                return True
        return bool(reader.recv(1, socket.MSG_PEEK | flags))
    except ConnectionResetError:
        return False
    except (ValueError, OSError):
        return True


class _InFlightStatusCall:
    __slots__ = ("event", "result", "error", "readers", "pending")

    def __init__(self) -> None:
        self.pending = False
        self.readers: list[socket.socket | None] = []
        self.event = threading.Event()
        self.result: tuple[int, dict[str, Any]] | None = None
        self.error: BaseException | None = None


def _run_status_singleflight(
    server: Any,
    key: tuple[object, ...],
    producer: Callable[[], tuple[int, dict[str, Any]]],
    *,
    reader: socket.socket | None = None,
    fresh: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Coalesce concurrent identical status reads on the same server instance.

    Zero TTL staleness: the slot is removed immediately when the leader finishes,
    so every subsequent sequential request executes a fresh read.
    """
    # Serialize first access as well as replacement. Producers and waiters
    # run outside the lock. A detached producer only signals its own waiters.
    with _STATUS_SLOTS_LOCK:
        slots = getattr(server, "_status_singleflight_slots", None)
        if slots is None:
            slots = server._status_singleflight_slots = {}
        call = slots.get(key)
        # A workspace refresh may follow a mutation. Join only a batch
        # whose registry and history reads have not started yet.
        previous = None
        if fresh:
            is_leader = call is None or not call.pending
            if is_leader:
                previous = call
        else:
            is_leader = call is None or not any(map(_reader_connected, call.readers))
        if is_leader:
            call = slots[key] = _InFlightStatusCall()
            call.pending = previous is not None
        call.readers.append(reader)

    if not is_leader:
        call.event.wait()
        if call.error is not None:
            raise call.error
        assert call.result is not None
        return call.result

    try:
        if previous is not None:
            # A stalled source must not permanently block future refreshes.
            # After one polling deadline, allow an independent fresh read.
            previous.event.wait(timeout=30)
            with _STATUS_SLOTS_LOCK:
                call.pending = False
            previous = None
        call.result = producer()
        return call.result
    except BaseException as exc:
        call.error = exc
        raise
    finally:
        with _STATUS_SLOTS_LOCK:
            if slots.get(key) is call:
                slots.pop(key, None)
        call.event.set()


def _status_access_denied(error: BaseException) -> bool:
    """Recognize permission causes without reclassifying unrelated I/O failures."""
    current: BaseException | None = error
    seen: set[int] = set()
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        if isinstance(current, EffectRuntimeRemoteError):
            return (
                isinstance(current, EffectRuntimePermanentIOError)
                and current.diagnostic_code == "io_permission_denied"
            )
        if isinstance(current, OSError):
            winerror = getattr(current, "winerror", None)
            if winerror is not None:
                # Windows also maps sharing/lock violations to PermissionError.
                return type(winerror) is int and winerror in {5, 65}
            if isinstance(current, PermissionError) or current.errno in {
                errno.EACCES, errno.EPERM,
            }:
                return True
        if current.__cause__ is not None:
            current = current.__cause__
        elif (
            isinstance(current, EffectRuntimeStartupError)
            and current.diagnostic_code in {
                "runtime_launch_failed", "runtime_request_failed",
            }
            and not current.__suppress_context__
        ):
            current = current.__context__
        else:
            break
    return False


class ChatStatusRequestMixin(StatusSurfaceRequestMixin):
    """Serve the full dashboard status contract through the Chat origin."""

    server: Any

    def _send_error(self, message: str, **kwargs: Any) -> None:
        raise NotImplementedError

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        raise NotImplementedError

    def _steward_unavailable(self) -> None:
        self._send_error("The original steward conversation is unavailable. Check local access and retry.",
                         status=409, error_code="wrong_manager_session")

    def _app_steward(self) -> None:
        """Read the local conversation selection without consulting a transport."""
        bindings = self.server.runtime_controller.project_contexts.conversation_bindings
        if bindings is None:
            return self._steward_unavailable()
        try:
            target = bindings.app_steward_target()
        except (ValueError, KeyError, OSError, RuntimeError):
            return self._steward_unavailable()
        self._send_json({"ok": True, **target})

    def _chat_status(self) -> None:
        try:
            registry = load_registry(self.server.registry_path)
            selected = self.server.selected_goal_id
            if selected:
                registry = {**registry, "goals": [g for g in registry_goals(registry) if g["id"] == selected]}
            projection = build_bounded_chat_status_projection(registry=registry, selected_goal_id=selected)
        except (OSError, ValueError):
            self._send_error("Goal status is unavailable.", status=503)
            return
        self._send_json(projection)

    def _agent_decision(self) -> None:
        """Read one registered local lane through the scheduler's effect-free preview."""
        from ..agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
        from ..control_plane.quota.effective_action import EffectiveAction
        from ..capabilities.native_chat.steward_commands import native_command

        if not self._require_loopback_origin():
            return
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        if set(query) != {"goal_id", "agent_id"} or any(len(v) != 1 or not v[0] for v in query.values()):
            self._send_error("Select one Goal and one registered Agent.", status=400)
            return
        goal_id, agent_id = query["goal_id"][0], query["agent_id"][0]
        if self.server.selected_goal_id and self.server.selected_goal_id != goal_id:
            self._send_error("Goal is outside this workspace.", status=404)
            return
        try:
            registry_path = self.server.registry_path
            goal = load_goal_from_registry(registry_path, goal_id)
            if agent_id not in registered_agent_ids_for_goal(goal):
                self._send_error("This Agent is unavailable in the selected Goal.", status=404)
                return
            decision = native_command(self.server.runtime_controller, [
                "quota", "should-run", "--dry-run", "--scheduler-observation",
                f"--goal-id={goal_id}", f"--agent-id={agent_id}",
            ])
            if (decision.get("goal_id") != goal_id or (decision.get("agent_identity") or {}).get("agent_id") != agent_id
                    or not decision.get("effective_action") or load_goal_from_registry(registry_path, goal_id) != goal):
                self._send_error("The decision no longer matches the selected Agent.", status=409)
                return
            # An unbound recommendation can describe earlier Goal work, even on a terminal lane.
            selected = decision.get("selected_todo") or {}
            describe_work = bool(selected.get("todo_id")) or decision["effective_action"] == EffectiveAction.OPERATOR_GATE_NOTIFY.value
            self._send_json({
                "goal_id": goal_id, "agent_id": agent_id, "effective_action": decision["effective_action"],
                "description": public_safe_compact_text(
                    decision.get("recommended_action") if describe_work else decision.get("reason"), limit=320),
            })
        except (OSError, RuntimeError, ValueError):
            self._send_error("The selected Agent's next action is temporarily unavailable.", status=503)

    def _delivery_review(self) -> None:
        with effect_runtime_request_scope():
            self._status(delivery_review=True)

    def _status(self, *, delivery_review: bool = False) -> None:
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        query_error_code = "invalid_goal_activation"
        try:
            activation_state_filter = parse_goal_activation_filter(query)
            query_error_code = "invalid_workspace_query"
            views = query.get("view")
            if views is not None and (delivery_review or views != ["workspace-directory"]):
                raise ValueError("unsupported workspace status view")
            if delivery_review and not self._require_loopback_origin():
                return
            requested_goals = query.get("goal_id")
            goal_id = self.server.selected_goal_id
            if requested_goals is not None:
                if len(requested_goals) != 1 or not requested_goals[0].strip():
                    raise ValueError("one nonempty goal_id is required")
                requested_goal = requested_goals[0]
                validate_goal_id(requested_goal)
                if goal_id and requested_goal != goal_id:
                    raise ValueError("goal_id is outside this workspace")
                goal_id = requested_goal
            if delivery_review and not goal_id:
                raise ValueError("delivery review requires one goal_id")
        except ValueError as exc:
            self._send_error(
                str(exc),
                status=400,
                error_code=query_error_code,
            )
            return
        try:
            workspace = not query and goal_id is None and not delivery_review
            scoped_root = None if workspace else goal_read_runtime_root(self.server)
            registry = {}
            if views is not None or requested_goals is not None or delivery_review:
                # Discovery reads only metadata. Full status/runtime reads keep
                # their existing lifecycle-only profile refusal.
                registry = (_discovery_registry(self.server.registry_path) if views == ["workspace-directory"]
                    else load_registry(self.server.registry_path))
                directory = workspace_goal_directory(registry, selected_goal_id=goal_id)
                if goal_id and not directory["goals"]:
                    self._send_error("Goal is no longer registered.", status=404)
                    return
                if views == ["workspace-directory"]:
                    directory["contract"] = _discovery_contract(self.server.registry_path)
                    # Discovery stays metadata-only: redact with the roots this
                    # server knows, without requiring the full runtime wiring.
                    runtime_root = getattr(self.server, "runtime_root", None)
                    directory = _redact_json_value(
                        directory,
                        protected_paths=[
                            self.server.registry_path,
                            *(getattr(self.server, "scan_roots", None) or []),
                            *([runtime_root] if runtime_root else []),
                        ],
                    )
                    self._send_json(directory)
                    return
            linked = None
            if goal_id and registry.get("goal_source_links"):
                from ..control_plane.status.goal_source import SourceScopeError
                from ..presentation.goal_source_routing import goal_source_catalog
                catalog = goal_source_catalog(self.server)
                if delivery_review and catalog.resolve(goal_id, registry):
                    self._send_error("Execution review belongs to the original Goal runtime.", status=403)
                    return
                try:
                    linked = catalog.status(goal_id, registry)
                except SourceScopeError:
                    self._send_error("The original Goal is no longer available in this source.",
                                     status=409)
                    return
                except (OSError, subprocess.SubprocessError):
                    self._send_error("The original Goal source is unavailable; its link is preserved.",
                                     status=503, error_code="goal_source_unavailable")
                    return

            def produce() -> tuple[int, dict[str, Any]]:
                status_runtime_root = goal_read_runtime_root(self.server) if workspace else scoped_root
                collect = getattr(self.server, "workspace_status_reader", None) if workspace else None
                projection = linked if linked is not None else (collect or collect_status)(
                    registry_path=self.server.registry_path,
                    # The Chat service already starts on an absent registry as an
                    # empty workspace (serve_chat); its status reports the same
                    # fact as a warning, so a fresh install is not a failed source.
                    allow_missing_registry=True,
                    runtime_root_override=status_runtime_root,
                    limit=self.server.limit,
                    goal_id=goal_id,
                    include_zcode_goal_eligibility=not delivery_review,
                    include_task_graph=delivery_review,
                    activation_state_filter=activation_state_filter,
                    include_goal_subagent_configuration=(
                        goal_subagent_configuration_enabled(self.server)
                    ),
                )
                if requested_goals is not None or delivery_review:
                    latest = workspace_goal_directory(
                        load_registry(self.server.registry_path)
                    )
                    if latest["registry_revision"] != directory["registry_revision"]:
                        return 409, {"error": "Goal directory changed; refresh the workspace."}
                    projection["workspace_registry_revision"] = directory[
                        "registry_revision"
                    ]
                if not delivery_review:
                    reward_write_enabled = bool(getattr(self.server, "reward_write_enabled", False))
                    control_plane_write_enabled = bool(getattr(self.server, "control_plane_write_enabled", False))
                    projection["local_dashboard_api"] = {
                        **(projection.get("local_dashboard_api") or {}),
                        "source": "chat",
                        "status_url": "/status.json",
                        "review_material_url": DEFAULT_REVIEW_MATERIAL_PATH,
                        "presentation_surfaces_url": DEFAULT_EXTENSION_PRESENTATION_SURFACES_PATH,
                        "presentation_detail_url": DEFAULT_EXTENSION_PROJECTION_PATH,
                        "periodic_report_index_url": DEFAULT_PERIODIC_REPORT_INDEX_PATH,
                        "periodic_report_detail_url": DEFAULT_PERIODIC_REPORT_PROJECTION_PATH,
                        "ssh_hosts_url": DEFAULT_SSH_HOSTS_PATH,
                        "reward_dry_run_url": DEFAULT_REWARD_DRY_RUN_PATH,
                        "reward_append_url": DEFAULT_REWARD_APPEND_PATH if reward_write_enabled else None,
                        "reward_write_enabled": reward_write_enabled,
                        "configure_goal_dry_run_url": DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH,
                        "configure_goal_apply_url": DEFAULT_CONFIGURE_GOAL_APPLY_PATH if control_plane_write_enabled else None,
                        "control_plane_write_enabled": control_plane_write_enabled,
                    }
                    if linked is None:
                        from collections.abc import Mapping

                        codex_obs = codex_thread_observers(
                            cache_root=self.server.runtime_root
                            / "observation-cache"
                            / "codex-activity",
                        )
                        combined_observers = (
                            {**antigravity_thread_observers(), **dict(codex_obs)}
                            if isinstance(codex_obs, Mapping)
                            else codex_obs
                        )
                        attach_host_thread_activity(
                            projection,
                            observers=combined_observers,
                        )
                        attach_host_delivery_windows(
                            projection,
                            expectations=lambda scopes: {
                                **antigravity_delivery_expectations(scopes),
                                **codex_delivery_expectations(scopes),
                            },
                        )
                if delivery_review:
                    if projection.get("ok") is not True:
                        return 503, {"error": "Delivery review sources are unavailable."}
                    item = next((row for row in projection.get("attention_queue", {}).get("items", [])
                                 if row.get("goal_id") == goal_id), {})
                    goal = next((row for row in projection.get("run_history", {}).get("goals", [])
                                 if row.get("id") == goal_id), {})
                    goal_map = _goal_task_map(self.server, goal_id)
                    observed_at = now_utc_iso()
                    components = [item.get("task_graph_projection"), goal_map, goal.get("acceptance_observation")]
                    upstream = [value for value in [projection.get("projection_envelope"),
                        goal_map.get("projection_envelope") if goal_map else None] if isinstance(value, dict)]
                    sources = []
                    if not isinstance(projection.get("projection_envelope"), dict):
                        sources.append(source_fact("status", read_status="not_read"))
                    if goal_map is None:
                        sources.append(source_fact("goal_todos", read_status="unreadable"))
                    missing = sum(value is None for value in components)
                    envelope = seal_projection_envelope(
                        projection="delivery_review", observed_at=observed_at,
                        sources=sources, upstream=upstream,
                        coverage={"scope": "selected_goal_delivery", "expected_count": 3,
                            "included_count": 3 - missing,
                            "omitted": [{"reason": "unavailable_components", "count": missing}] if missing else []},
                    )
                    projection = {
                        "ok": True,
                        "goal_id": goal_id,
                        "observed_at": observed_at,
                        "projection_envelope": envelope,
                        "graph": item.get("task_graph_projection"),
                        "goal_map": goal_map,
                        "acceptance": goal.get("acceptance_observation"),
                    }
                protected_paths = [
                    self.server.registry_path,
                    *self.server.scan_roots,
                    self.server.runtime_root,
                    *([status_runtime_root] if status_runtime_root else []),
                ]
                projection = _redact_json_value(
                    projection,
                    protected_paths=protected_paths,
                )
                if delivery_review:
                    # Validate the outbound view, after removing owner-local paths.
                    validate_public_safe_value(projection)
                return 200, projection

            if workspace:
                status_code, projection = _run_status_singleflight(
                    self.server, (None,), produce, fresh=True,
                )
            elif requested_goals is None or delivery_review or linked is not None:
                status_code, projection = produce()
            else:
                key = (goal_id, activation_state_filter, directory["registry_revision"], scoped_root)
                status_code, projection = _run_status_singleflight(
                    self.server, key, produce, reader=getattr(self, "connection", None),
                )
            if status_code != 200:
                self._send_error(projection["error"], status=status_code)
                return
        except Exception as exc:  # noqa: BLE001 - do not expose local projection failures.
            # The storage owner already exposes inspection and reviewed import.
            # Preserve its typed refusal, not private paths or migration payloads.
            if isinstance(exc, LocalCoordinationAuthorityUnavailable) and exc.code == "canonical_authority_required":
                self._send_error(
                    "This Goal needs a storage upgrade. Open its storage settings to review recovery.",
                    status=503,
                    error_code=exc.code,
                )
                return
            self._send_error(
                "LoopX status could not be projected for the workspace.",
                status=500,
                error_code=(
                    "workspace_status_access_denied"
                    if requested_goals is not None
                    and views is None
                    and _status_access_denied(exc)
                    else None
                ),
            )
            return
        self._send_json(projection)


def _compact_status_text(value: Any, *, limit: int = 600) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _compact_todo(item: dict[str, Any], *, protected_paths: list[Path]) -> dict[str, Any]:
    return {
        "todo_id": _compact_status_text(item.get("todo_id"), limit=100) or None,
        "role": _compact_status_text(item.get("role"), limit=40) or None,
        "status": _compact_status_text(item.get("status"), limit=40) or ("done" if item.get("done") else "open"),
        "priority": _compact_status_text(item.get("priority"), limit=60) or None,
        "text": _compact_status_text(
            redact_local_paths(str(item.get("text") or item.get("title") or ""), protected_paths=protected_paths)
        ),
        "action_kind": _compact_status_text(item.get("action_kind"), limit=100) or None,
        "task_class": _compact_status_text(item.get("task_class"), limit=100) or None,
        "claimed_by": _compact_status_text(item.get("claimed_by"), limit=100) or None,
        "evidence": _compact_status_text(
            redact_local_paths(str(item.get("evidence") or item.get("note") or ""), protected_paths=protected_paths)
        )
        or None,
    }


def _goal_todos(queue_item: dict[str, Any], *, protected_paths: list[Path]) -> list[dict[str, Any]]:
    asset = queue_item.get("project_asset") if isinstance(queue_item.get("project_asset"), dict) else {}
    todos: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role in ("user", "agent"):
        group = queue_item.get(f"{role}_todos")
        if not isinstance(group, dict):
            group = asset.get(f"{role}_todos")
        items = group.get("items") if isinstance(group, dict) else []
        for raw in items if isinstance(items, list) else []:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            item.setdefault("role", role)
            compact = _compact_todo(item, protected_paths=protected_paths)
            key = str(compact.get("todo_id") or compact.get("text") or "")
            if key and key not in seen:
                seen.add(key)
                todos.append(compact)
    return todos[:40]


def build_chat_status_projection(
    *,
    registry: dict[str, Any],
    status_payload: dict[str, Any],
    selected_goal_id: str | None,
) -> dict[str, Any]:
    """Project queue-backed Goal status for the Chat status response."""
    from .server import _goal_public_context

    queue = status_payload.get("attention_queue")
    queue_items = queue.get("items") if isinstance(queue, dict) else []
    queue_by_goal = {
        str(item.get("goal_id") or ""): item
        for item in (queue_items if isinstance(queue_items, list) else []) if isinstance(item, dict)
    }
    goals: list[dict[str, Any]] = []
    for raw_goal in registry_goals(registry):
        goal_id = str(raw_goal.get("id") or "")
        context = _goal_public_context(registry, raw_goal)
        protected_paths = [context["project"], context["runtime_root"]]
        item = queue_by_goal.get(goal_id, {})
        asset = item.get("project_asset") if isinstance(item.get("project_asset"), dict) else {}
        todos = _goal_todos(item, protected_paths=protected_paths)
        open_todos = [todo for todo in todos if todo.get("status") not in {"done", "completed", "closed"}]
        top_todo = next((todo for todo in open_todos if todo.get("role") == "agent"), None) or (open_todos[0] if open_todos else None)
        evidence = [str(todo.get("evidence")) for todo in todos if todo.get("evidence")][:4]
        latest_validation = asset.get("latest_validation")
        if isinstance(latest_validation, dict) and latest_validation.get("summary"):
            evidence.insert(0, _compact_status_text(latest_validation.get("summary")))
        quota = item.get("quota") if isinstance(item.get("quota"), dict) else {}
        raw_gate = asset.get("gate") or item.get("status")
        raw_next_action = asset.get("next_action") or item.get("recommended_action")
        goals.append({
            "goal_id": goal_id,
            "title": redact_local_paths(context["title"], protected_paths=protected_paths),
            "objective": redact_local_paths(context["objective"], protected_paths=protected_paths),
            "status": _compact_status_text(item.get("status"), limit=100),
            "waiting_on": _compact_status_text(item.get("waiting_on"), limit=80) or None,
            "severity": _compact_status_text(item.get("severity"), limit=60),
            "gate": _compact_status_text(redact_local_paths(str(raw_gate or "clear"), protected_paths=protected_paths), limit=240),
            "next_action": _compact_status_text(
                redact_local_paths(str(raw_next_action or "Review the next bounded proposal."), protected_paths=protected_paths)
            ),
            "top_todo": top_todo,
            "todos": todos,
            "evidence": [_compact_status_text(redact_local_paths(value, protected_paths=protected_paths)) for value in evidence if value],
            "quota": {
                "state": _compact_status_text(quota.get("state"), limit=80) or None,
                "spent_slots": quota.get("spent_slots"),
                "allowed_slots": quota.get("allowed_slots"),
                "reason": _compact_status_text(quota.get("reason"), limit=240) or None,
            },
        })
    effective_selected = selected_goal_id or (goals[0]["goal_id"] if len(goals) == 1 else None)
    return {
        "ok": bool(status_payload.get("ok", True)),
        "schema_version": "loopx_chat_status_v0",
        "selected_goal_id": effective_selected,
        "goal_count": len(goals),
        "goals": goals,
    }


def build_bounded_chat_status_projection(
    *,
    registry: dict[str, Any],
    selected_goal_id: str | None,
) -> dict[str, Any]:
    """Build Chat's first-screen projection from bounded local state only."""
    items: list[dict[str, Any]] = []
    for raw_goal in registry_goals(registry):
        goal_id = str(raw_goal.get("id") or "")
        project = Path(str(raw_goal.get("repo") or ".")).expanduser().resolve()
        state_path = resolve_state_file(project, raw_goal.get("state_file"))
        state_text = ""
        if state_path is not None and state_path.is_file():
            try:
                state_text = state_path.read_text(encoding="utf-8")
            except OSError:
                state_text = ""
        structured = build_active_state_structured_projection(state_text, goal_id=goal_id)
        frontmatter = structured.get("frontmatter") if isinstance(structured.get("frontmatter"), dict) else {}
        todos = structured.get("todos") if isinstance(structured.get("todos"), dict) else {}
        user_todos = todos.get("user") if isinstance(todos.get("user"), dict) else {"items": [], "open_count": 0}
        agent_todos = todos.get("agent") if isinstance(todos.get("agent"), dict) else {"items": [], "open_count": 0}
        user_open = int(user_todos.get("open_count") or 0)
        agent_open = int(agent_todos.get("open_count") or 0)
        next_action = structured.get("next_action") if isinstance(structured.get("next_action"), dict) else {}
        next_action_text = _compact_status_text(next_action.get("first"))
        waiting_on = _compact_status_text(frontmatter.get("waiting_on"), limit=80) or (
            "user_or_controller" if user_open else ("codex" if agent_open else "")
        )
        gate = _compact_status_text(frontmatter.get("gate"), limit=120) or (
            "user_review_required" if user_open else "clear"
        )
        next_proposal = next_action_text or "Review the next bounded proposal."
        items.append({
            "goal_id": goal_id,
            "status": _compact_status_text(frontmatter.get("status"), limit=100)
            or _compact_status_text(raw_goal.get("status"), limit=100),
            "waiting_on": waiting_on or None,
            "severity": "action" if user_open or agent_open else "info",
            "recommended_action": next_proposal,
            "user_todos": user_todos,
            "agent_todos": agent_todos,
            "project_asset": {"gate": gate, "next_action": next_proposal, "user_todos": user_todos, "agent_todos": agent_todos},
        })
    return build_chat_status_projection(
        registry=registry,
        status_payload={"ok": True, "attention_queue": {"items": items}},
        selected_goal_id=selected_goal_id,
    )
