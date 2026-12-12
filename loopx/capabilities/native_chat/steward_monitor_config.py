"""Native monitor configuration and pause/enable mutation helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
import re
from typing import Protocol

from ...agent_registry import load_goal_from_registry
from ...control_plane.goals.activation import goal_is_stopped
from ...control_plane.projects.registry_codec import load_registry
from ...control_plane.runtime.time import now_utc
from ...control_plane.scheduler.monitor_todo import monitor_cadence_delta
from ...file_lock import exclusive_file_lock
from ...registry import registry_goals
from ..issue_fix.github_public import _REPO_PATTERN
from .steward_commands import native_command
from .steward_managed_mode import StewardManagedMode
from .steward_monitor_turns import (
    TARGET,
    StewardAcquireLeaseFn,
    StewardControllerProtocol,
    StewardNativeCommandFn,
    StewardReadTodosFn,
    StewardReleaseLeaseFn,
    StewardTodoRecord,
    _coerce_dict,
    write_steward_monitor_scope,
)

_GITHUB_HTTPS_REMOTE_RE = re.compile(
    r"^https?://github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?/?$", re.IGNORECASE
)
_GITHUB_SSH_REMOTE_RE = re.compile(
    r"^(?:ssh://)?git@github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", re.IGNORECASE
)


def _normalize_github_repo_slug(raw_value: object) -> str | None:
    if not isinstance(raw_value, str):
        return None
    candidate = raw_value.strip()
    if not candidate:
        return None
    if candidate.startswith("git:github.com/"):
        candidate = candidate.removeprefix("git:github.com/")
    else:
        https_match = _GITHUB_HTTPS_REMOTE_RE.fullmatch(candidate)
        ssh_match = _GITHUB_SSH_REMOTE_RE.fullmatch(candidate)
        if https_match:
            candidate = https_match.group(1)
        elif ssh_match:
            candidate = ssh_match.group(1)
    if candidate.endswith(".git"):
        candidate = candidate[:-4]
    if not _REPO_PATTERN.fullmatch(candidate):
        return None
    owner, repo = candidate.split("/", 1)
    if owner in {".", ".."} or repo in {".", ".."}:
        return None
    return candidate


def _extract_github_slug_from_git_config(repo_path: object) -> str | None:
    """Resolve a GitHub owner/repo slug from a local git repo's origin remote."""
    if not isinstance(repo_path, str) or not repo_path.strip():
        return None
    try:
        base = Path(repo_path).expanduser()
        git_marker = base / ".git"
        if git_marker.is_dir():
            config_path = git_marker / "config"
        elif git_marker.is_file():
            first_line = git_marker.read_text(encoding="utf-8", errors="ignore").splitlines()
            gitdir_line = next((line.strip() for line in first_line if line.strip().startswith("gitdir:")), "")
            if not gitdir_line:
                return None
            raw_gitdir = gitdir_line.removeprefix("gitdir:").strip()
            gitdir = Path(raw_gitdir) if Path(raw_gitdir).is_absolute() else (base / raw_gitdir)
            common_dir_file = gitdir / "commondir"
            if common_dir_file.is_file():
                rel_common = common_dir_file.read_text(encoding="utf-8", errors="ignore").strip()
                gitdir = Path(rel_common) if Path(rel_common).is_absolute() else (gitdir / rel_common)
            config_path = gitdir / "config"
        else:
            return None
        if not config_path.is_file():
            return None
        in_origin = False
        for raw_line in config_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith(";"):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_origin = line.lower() == '[remote "origin"]'
                continue
            if in_origin and line.lower().startswith("url"):
                _, sep, value = line.partition("=")
                if sep:
                    slug = _normalize_github_repo_slug(value.strip())
                    if slug is not None:
                        return slug
    except OSError:
        return None
    return None


def authorized_goals_for_steward_presets(
    controller: StewardControllerProtocol,
    *,
    session: Mapping[str, object] | None,
    actor_goal_id: str | None = None,
) -> list[dict[str, object]]:
    """Build sanitized authorized Goal metadata for standard monitor preset resolution."""
    registry_path = getattr(controller, "registry_path", None)
    if not isinstance(registry_path, Path) or not registry_path.is_file():
        return []
    try:
        registry = load_registry(registry_path)
        goals = registry_goals(registry)
    except (OSError, ValueError, TypeError, KeyError):
        return []
    allowed_ids: set[str] | None = None
    bindings = getattr(getattr(controller, "project_contexts", None), "conversation_bindings", None)
    if bindings is not None and isinstance(session, Mapping):
        try:
            scoped = bindings.steward_scope({str(k): v for k, v in session.items()})
            if isinstance(scoped, list):
                allowed_ids = {str(item) for item in scoped if isinstance(item, str) and item}
        except (OSError, ValueError, TypeError, KeyError):
            allowed_ids = None
    projected: list[dict[str, object]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        gid = str(goal.get("id") or "").strip()
        if not gid or (actor_goal_id and gid == actor_goal_id):
            continue
        if allowed_ids is not None and gid not in allowed_ids:
            continue
        stopped = goal_is_stopped(dict(goal))
        status = str(goal.get("status") or "active")
        slug: str | None = None
        for key in ("github_repository", "repository", "task_repository"):
            slug = _normalize_github_repo_slug(goal.get(key))
            if slug is not None:
                break
        if slug is None:
            slug = _extract_github_slug_from_git_config(goal.get("repo"))
        authors: list[str] = []
        raw_control_plane = goal.get("control_plane")
        sources: list[Mapping[str, object]] = [goal]
        if isinstance(raw_control_plane, Mapping):
            sources.append(raw_control_plane)
        for source in sources:
            for key in ("github_authors", "pr_authors"):
                raw_authors = source.get(key)
                if isinstance(raw_authors, Sequence) and not isinstance(raw_authors, (str, bytes)):
                    for item in raw_authors:
                        if isinstance(item, str) and item.strip():
                            authors.append(item.strip().lower())
        entry: dict[str, object] = {
            "goal_id": gid,
            "status": status,
            "activation_state": "stopped" if stopped else "active",
            "stopped": stopped,
        }
        if slug is not None:
            entry["github_repository"] = slug
        if authors:
            entry["github_authors"] = sorted(set(authors))
        projected.append(entry)
    return projected


class _CurrentMonitorFn(Protocol):
    def __call__(
        self,
        actor: Mapping[str, object],
        *,
        todos: Sequence[StewardTodoRecord] | None = None,
    ) -> StewardTodoRecord | None: ...


class _ClearHintFn(Protocol):
    def __call__(self, binding_id: str) -> None: ...


def _apply_configure_mutation(
    controller: StewardControllerProtocol,
    *,
    binding_id: str,
    actor: Mapping[str, object],
    plan: Mapping[str, object],
    plan_id: str,
    todo: Mapping[str, object] | None,
    operation: str,
    cadence_minutes: int,
    current_monitor: _CurrentMonitorFn,
    acquire_lease: StewardAcquireLeaseFn,
    release_lease: StewardReleaseLeaseFn,
    clear_next_check_hint: _ClearHintFn,
    run_command: StewardNativeCommandFn = native_command,
) -> dict[str, object]:
    args = [
        "todo",
        "update" if todo else "add",
        "--goal-id",
        str(actor["goal_id"]),
        "--role",
        "agent",
        "--execute",
    ]
    lease: dict[str, object] = {}
    if todo:
        args += ["--agent-id", str(actor["agent_id"]), "--todo-id", str(todo["todo_id"])]
        if operation == "pause":
            if todo["status"] == "blocked":
                return {
                    "ok": True,
                    "applied": True,
                    "plan": plan,
                    "monitor": todo,
                    "model_invoked": False,
                }
            receipt = run_command(
                controller,
                [
                    *args,
                    "--update-operation-id",
                    "pause." + plan_id,
                    "--status",
                    "blocked",
                    "--clear-resume-when",
                    "--reason",
                    "Owner paused native monitoring.",
                ],
            )
            clear_next_check_hint(binding_id)
            return {
                "ok": True,
                "applied": True,
                "plan": plan,
                "receipt": receipt,
                "monitor": current_monitor(actor),
                "model_invoked": False,
            }
        if todo["status"] == "blocked":
            run_command(
                controller,
                [
                    *args,
                    "--update-operation-id",
                    "resume." + plan_id,
                    "--status",
                    "open",
                    "--clear-resume-when",
                    "--reason",
                    "Owner enabled native monitoring.",
                ],
            )
        key = "configure." + plan_id
        raw_lease = acquire_lease(actor, todo, key)["lease"]
        if not isinstance(raw_lease, Mapping):
            raise ValueError("task lease unavailable")
        lease = _coerce_dict(raw_lease)
        args += [
            "--update-operation-id",
            key,
            "--status",
            "open",
            "--reason",
            "Owner configured the native monitor cadence.",
            "--task-lease-idempotency-key",
            key,
            "--task-lease-expected-version",
            str(lease["version"]),
        ]
    else:
        args += [
            "--text",
            "Observe the original steward's authorized local Goal portfolio; retain coverage gaps and original requests.",
            "--operation-id",
            "steward-monitor." + binding_id,
            "--task-class",
            "continuous_monitor",
            "--action-kind",
            "local_runtime_observe",
            "--continuation-policy",
            "same_agent_non_delivery",
            "--claimed-by",
            str(actor["agent_id"]),
            "--required-capability",
            "filesystem",
            "--target-key",
            TARGET,
            "--watch-only",
        ]
    if operation == "enable":
        due = now_utc() + timedelta(minutes=cadence_minutes) if todo else now_utc()
        args += ["--cadence", f"{cadence_minutes}m", "--next-due-at", due.isoformat()]
    try:
        receipt = run_command(controller, args)
    finally:
        if todo:
            release_lease(actor, todo, lease)
    clear_next_check_hint(binding_id)
    return {
        "ok": True,
        "applied": True,
        "plan": plan,
        "receipt": receipt,
        "monitor": current_monitor(actor),
        "model_invoked": False,
    }


def _apply_single_preset_mutation(
    controller: StewardControllerProtocol,
    *,
    binding_id: str,
    actor: Mapping[str, object],
    plan_id: str,
    preset_plan: Mapping[str, object],
    acquire_lease: StewardAcquireLeaseFn,
    release_lease: StewardReleaseLeaseFn,
    run_command: StewardNativeCommandFn,
) -> dict[str, object] | None:
    action = str(preset_plan.get("planned_action") or "keep")
    if action in {"keep", "skip"}:
        return None
    preset_id = str(preset_plan["preset_id"])
    target_key = str(preset_plan["target_key"])
    raw_cadence = preset_plan["cadence_minutes"]
    if not isinstance(raw_cadence, int) or isinstance(raw_cadence, bool):
        raise TypeError("monitor preset plan cadence_minutes must be an int")
    cadence_minutes = raw_cadence
    raw_todo = preset_plan.get("todo")
    if raw_todo is not None and not isinstance(raw_todo, Mapping):
        raise TypeError("monitor preset plan todo must be a mapping or None")
    todo = _coerce_dict(raw_todo) if isinstance(raw_todo, Mapping) else None
    raw_scope = preset_plan.get("signal_scope")
    if (
        action == "enable"
        and target_key != TARGET
        and isinstance(raw_scope, Mapping)
    ):
        write_steward_monitor_scope(
            controller.coordination_runtime_root,
            str(actor["goal_id"]),
            target_key,
            raw_scope,
        )
    if action == "pause":
        if todo is None or todo.get("status") == "blocked":
            return None
        return run_command(
            controller,
            [
                "todo",
                "update",
                "--goal-id",
                str(actor["goal_id"]),
                "--role",
                "agent",
                "--agent-id",
                str(actor["agent_id"]),
                "--todo-id",
                str(todo["todo_id"]),
                "--update-operation-id",
                f"pause.{preset_id}.{plan_id}",
                "--status",
                "blocked",
                "--clear-resume-when",
                "--reason",
                f"Owner paused steward monitor preset {preset_id}.",
                "--execute",
            ],
        )
    if todo is not None:
        current_delta = monitor_cadence_delta(todo.get("cadence"))
        if todo.get("status") == "open" and current_delta == timedelta(minutes=cadence_minutes):
            return None
        base_args = [
            "todo",
            "update",
            "--goal-id",
            str(actor["goal_id"]),
            "--role",
            "agent",
            "--agent-id",
            str(actor["agent_id"]),
            "--todo-id",
            str(todo["todo_id"]),
            "--execute",
        ]
        if todo.get("status") == "blocked":
            run_command(
                controller,
                [
                    *base_args,
                    "--update-operation-id",
                    f"resume.{preset_id}.{plan_id}",
                    "--status",
                    "open",
                    "--clear-resume-when",
                    "--reason",
                    f"Owner enabled steward monitor preset {preset_id}.",
                ],
            )
        key = f"configure.{preset_id}.{plan_id}"
        raw_lease = acquire_lease(actor, todo, key)["lease"]
        if not isinstance(raw_lease, Mapping):
            raise ValueError("task lease unavailable")
        lease = _coerce_dict(raw_lease)
        due = now_utc() + timedelta(minutes=cadence_minutes)
        try:
            return run_command(
                controller,
                [
                    *base_args,
                    "--update-operation-id",
                    key,
                    "--status",
                    "open",
                    "--reason",
                    f"Owner configured steward monitor preset {preset_id}.",
                    "--task-lease-idempotency-key",
                    key,
                    "--task-lease-expected-version",
                    str(lease["version"]),
                    "--cadence",
                    f"{cadence_minutes}m",
                    "--next-due-at",
                    due.isoformat(),
                ],
            )
        finally:
            release_lease(actor, todo, lease)
    op_id = (
        f"steward-monitor.{binding_id}"
        if preset_id == TARGET
        else f"steward-preset.{preset_id}.{binding_id}"
    )
    add_args = [
        "todo",
        "add",
        "--goal-id",
        str(actor["goal_id"]),
        "--role",
        "agent",
        "--execute",
        "--text",
        str(preset_plan["todo_text"]),
        "--operation-id",
        op_id,
        "--task-class",
        "continuous_monitor",
        "--action-kind",
        str(preset_plan.get("action_kind") or "triage"),
        "--continuation-policy",
        "same_agent_non_delivery",
        "--claimed-by",
        str(actor["agent_id"]),
        "--target-key",
        target_key,
        "--cadence",
        f"{cadence_minutes}m",
        "--next-due-at",
        now_utc().isoformat(),
    ]
    raw_caps = preset_plan.get("required_capabilities")
    if isinstance(raw_caps, Sequence) and not isinstance(raw_caps, (str, bytes)):
        for cap in raw_caps:
            if isinstance(cap, str) and cap:
                add_args += ["--required-capability", cap]
    if preset_plan.get("watch_only") is True:
        add_args.append("--watch-only")
    return run_command(controller, add_args)


def configure_steward_monitor(
    controller: StewardControllerProtocol,
    *,
    managed: StewardManagedMode,
    binding_id: str,
    operation: str,
    cadence_minutes: int = 120,
    presets: Sequence[Mapping[str, object]] | None = None,
    enable_standard_presets: bool = False,
    expected_plan_id: str | None = None,
    execute: bool = False,
    read_todos: StewardReadTodosFn,
    current_monitor: _CurrentMonitorFn,
    acquire_lease: StewardAcquireLeaseFn,
    release_lease: StewardReleaseLeaseFn,
    clear_next_check_hint: _ClearHintFn,
    run_command: StewardNativeCommandFn = native_command,
) -> dict[str, object]:
    """Preview or mutate the original steward's continuous monitor Todo(s)."""
    bindings = controller.project_contexts.conversation_bindings
    session = managed._session(binding_id, None)
    saved = _coerce_dict(session["steward_context"])
    selected = bindings.resolve(
        binding_id=binding_id,
        session=session,
        include_observation=True,
        origin="web",
        source_ref=saved["source_ref"],
        sender_ref=saved["operator_ref"],
        private_human_message=False,
        session_context=saved,
    )
    with (
        controller.lock,
        exclusive_file_lock(bindings.path, operation="configure_steward_monitor"),
    ):
        raw_bindings = bindings.read()["bindings"]
        if not isinstance(raw_bindings, Sequence) or isinstance(raw_bindings, (str, bytes)):
            raise TypeError("bindings payload must be a sequence")
        binding_rows = raw_bindings
        binding = next(
            _coerce_dict(row)
            for row in binding_rows
            if isinstance(row, Mapping) and row.get("binding_id") == binding_id
        )
        if binding != selected["binding"]:
            raise ValueError("the original steward authorization changed")
        actor_raw = binding.get("managed_actor")
        if not isinstance(actor_raw, Mapping) or not actor_raw:
            raise ValueError("prepare the original steward first")
        actor = _coerce_dict(actor_raw)
        goal = load_goal_from_registry(controller.registry_path, str(actor["goal_id"]))
        loaded_session = controller.store.load_session(str(session["session_id"]))
        authorized_goals = authorized_goals_for_steward_presets(
            controller,
            session=loaded_session if isinstance(loaded_session, Mapping) else session,
            actor_goal_id=str(actor["goal_id"]),
        )
        plan_payload: dict[str, object] = {
            "binding": binding,
            "session": _coerce_dict(loaded_session)
            if loaded_session is not None
            else None,
            "observation": selected["observation"],
            "workspace_path": str(managed._workspace(session)),
            "goal": managed._goal(str(actor["goal_id"])),
            "goal_active": bool(
                goal
                and goal.get("status") == "active"
                and not goal_is_stopped(goal)
            ),
            "operation": operation,
            "cadence_minutes": cadence_minutes,
            "todos": read_todos(actor),
            "authorized_goals": authorized_goals,
        }
        if presets is not None:
            plan_payload["presets"] = [
                {str(k): v for k, v in item.items()} for item in presets
            ]
        if enable_standard_presets:
            plan_payload["enable_standard_presets"] = True
        plan = bindings._core("collaboration.steward.monitor.plan", plan_payload)
        if not execute:
            return {"ok": True, "applied": False, "plan": plan}
        if expected_plan_id != plan["plan_id"]:
            raise ValueError("refresh the current native monitor preview")
        plan_id = str(plan["plan_id"])
        raw_todo = plan["todo"]
        if raw_todo is not None and not isinstance(raw_todo, Mapping):
            raise TypeError("monitor plan todo must be a mapping or None")
        todo = _coerce_dict(raw_todo) if isinstance(raw_todo, Mapping) else None
        planned_presets = plan.get("presets")
        if (
            (presets is not None or enable_standard_presets)
            and isinstance(planned_presets, Sequence)
            and not isinstance(planned_presets, (str, bytes))
        ):
            receipts: list[dict[str, object]] = []
            for preset_item in planned_presets:
                if not isinstance(preset_item, Mapping):
                    raise TypeError("monitor preset plan entry must be a mapping")
                receipt = _apply_single_preset_mutation(
                    controller,
                    binding_id=binding_id,
                    actor=actor,
                    plan_id=plan_id,
                    preset_plan=preset_item,
                    acquire_lease=acquire_lease,
                    release_lease=release_lease,
                    run_command=run_command,
                )
                if receipt is not None:
                    receipts.append(receipt)
            if receipts:
                clear_next_check_hint(binding_id)
            updated_todos = read_todos(actor)
            projected = bindings._core(
                "collaboration.steward.monitor.presets.project",
                {
                    "actor": actor,
                    "todos": updated_todos,
                    "authorized_goals": authorized_goals,
                },
            )
            return {
                "ok": True,
                "applied": True,
                "plan": plan,
                **({"receipt": receipts[-1]} if receipts else {}),
                "receipts": receipts,
                "monitor": current_monitor(actor, todos=updated_todos),
                "presets": projected.get("presets", []),
                "model_invoked": False,
            }
        if operation == "pause" and todo is None:
            return {"ok": True, "applied": True, "plan": plan}
        if (
            operation == "enable"
            and todo
            and todo["status"] == "open"
            and todo.get("cadence") == f"{cadence_minutes}m"
        ):
            return {
                "ok": True,
                "applied": True,
                "plan": plan,
                "monitor": todo,
                "model_invoked": False,
            }
        return _apply_configure_mutation(
            controller,
            binding_id=binding_id,
            actor=actor,
            plan=plan,
            plan_id=plan_id,
            todo=todo,
            operation=operation,
            cadence_minutes=cadence_minutes,
            current_monitor=current_monitor,
            acquire_lease=acquire_lease,
            release_lease=release_lease,
            clear_next_check_hint=clear_next_check_hint,
            run_command=run_command,
        )
