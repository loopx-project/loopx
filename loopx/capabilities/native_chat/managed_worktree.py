"""Local Git IO for admitted managed Sessions. No caller-provided checkout paths."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Mapping

from ...control_plane.agents.workspace_guard import (
    _git_command_output, _git_common_dir, _git_worktree_root,
    capture_delivery_workspace, delivery_workspace_repository,
)
from ...control_plane.runtime.time import parse_timestamp
from ...extensions.process_runtime import no_console_creationflags
from ...repository_identity import workspace_git_environment


def bind_initial_worktree(store: Any, row: dict[str, Any], reserved_session: str | None,
                          checkout: tuple[Path, str, str]) -> None:
    """Bind the verified directory to its reserved member before the first record is published."""
    from ...chat.endpoint_catalog import OAR_CHAT_ADAPTER_KIND, OAR_MANAGED_UNRESTRICTED_AGENT_IDS
    from ...chat_store import CHAT_SESSION_MODE_MANAGED

    if (not reserved_session or row["session_id"] != reserved_session or not row.get("managed_agent_id")
            or row["session_mode"] != CHAT_SESSION_MODE_MANAGED
            or row["agent_id"] not in OAR_MANAGED_UNRESTRICTED_AGENT_IDS
            or row["executor_endpoint_id"] != row["agent_id"] or row["adapter_kind"] != OAR_CHAT_ADAPTER_KIND):
        raise ValueError("the initial checkout requires a new managed native CLI Session")
    target, registration, source = checkout
    row.update(managed_worktree=str(target), managed_worktree_registration=registration,
               managed_worktree_source=source)
    observed_worktree(store, row)


def _location(store: Any, row: Mapping[str, Any]) -> tuple[Path, Path, str]:
    session = row["session_id"]
    if not re.fullmatch("[a-f0-9]{32}", session):
        raise ValueError("invalid managed Session identity")
    project = Path(row["managed_workspace_path"])
    # A provider switch keeps the original checkout namespace independently
    # of any credentials. The registration below still pins the directories.
    home = Path(row.get("managed_worktree_home") or row.get("codex_home") or store.root).resolve()
    if not project.is_absolute() or not project.name or not home.is_absolute():
        raise ValueError("the managed project is unavailable")
    name = "loopx-" + session
    return project, home / "worktrees" / name / project.name, "codex/" + name


def _directory_keys(directory: Path) -> tuple[str, str]:
    """The mount number is transient. Keep the old key only for a verified upgrade."""
    stamp = directory.stat()
    old = f"{stamp.st_dev}:{stamp.st_ino}"
    birth = getattr(stamp, "st_birthtime", None)
    if birth and birth > 0:
        return f"born:{float(birth).hex()}:{stamp.st_ino}", old
    # Some systems expose a persistent filesystem ID but no creation time.
    if hasattr(os, "statvfs"):
        fsid = getattr(os.statvfs(directory), "f_fsid", None)
        if fsid:
            return f"fs:{fsid}:{stamp.st_ino}", old
    return old, old


def _registrations(project: Path, target: Path, branch: str) -> tuple[str, str]:
    if target.resolve() != target or project == target:
        raise ValueError("the managed worktree is unavailable")
    # Observe the linked root, repository, admin directory and branch together.
    facts = (_git_command_output(target, "rev-parse", "--path-format=absolute", "--show-toplevel",
                                 "--git-common-dir", "--absolute-git-dir", "--symbolic-full-name", "HEAD") or "").splitlines()
    common = _git_common_dir(project)
    if not common or len(facts) != 4 or Path(facts[0]) != target or Path(facts[1]) != common:
        raise ValueError("the managed worktree registration changed")
    git_dir = Path(facts[2])
    if (git_dir.parent != common / "worktrees" or git_dir.resolve() != git_dir
            or facts[3] != "refs/heads/" + branch
            or (git_dir / "gitdir").read_text(encoding="utf-8").strip() != str(target / ".git")):
        raise ValueError("the managed worktree registration changed")
    current, legacy = zip(*(_directory_keys(directory) for directory in (common, git_dir, target)), strict=True)
    return _digest(current), _digest(legacy)


def _digest(keys: tuple[str, ...]) -> str:
    return hashlib.sha256((";".join(keys) + ";").encode()).hexdigest()


def _registration(project: Path, target: Path, branch: str) -> str:
    return _registrations(project, target, branch)[0]


def verified_worktree(store: Any, row: Mapping[str, Any]) -> tuple[Path | None, str | None]:
    """Return the checkout and, only on an exact legacy match, a durable replacement key."""
    if "managed_worktree" not in row:
        return None, None
    project, target, branch = _location(store, row)
    if row["managed_worktree"] != str(target):
        raise ValueError("the managed worktree binding changed")
    current, legacy = _registrations(project, target, branch)
    bound = row.get("managed_worktree_registration")
    if bound not in (current, legacy):
        raise ValueError("the managed worktree binding changed")
    return target, current if bound != current else None


def observed_worktree(store: Any, row: Mapping[str, Any]) -> Path | None:
    return verified_worktree(store, row)[0]


def _checkout(project: Path, target: Path, branch: str) -> str:
    if _git_worktree_root(project) != project or target.resolve() != target:
        raise ValueError("the original managed repository root is unavailable")
    # Recover only this Session's own interrupted publication. Never reset,
    # clean, prune, borrow a checkout or modify a user's local branch.
    if target.exists():
        return _registration(project, target, branch)
    return _add_checkout(project, target, branch)


def _default_ref(project: Path) -> str:
    upstream = _git_command_output(project, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD")
    if not upstream:
        upstream = "refs/remotes/origin/main" if _git_command_output(project, "remote", "get-url", "origin") else "HEAD"
    return upstream


def _default_revision(project: Path) -> str:
    revision = _git_command_output(project, "rev-parse", "--verify", _default_ref(project) + "^{commit}")
    if not revision or not re.fullmatch(r"[a-f0-9]{40,64}", revision):
        raise ValueError("the managed project's default branch is unavailable")
    return revision


def _add_checkout(project: Path, target: Path, branch: str, *, retained: str | None = None) -> str:
    options = [str(target), branch] if retained else ["--no-track", "-b", branch, str(target), _default_revision(project)]
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.resolve() != target or os.path.lexists(target):
        raise ValueError("the managed worktree directory changed")
    try:
        subprocess.run(
            ["git", "-C", str(project), "worktree", "add", *options],
            env=workspace_git_environment(), check=True, timeout=90, creationflags=no_console_creationflags(),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("the managed worktree could not be prepared") from None
    if retained and _git_command_output(target, "rev-parse", "HEAD") != retained:
        raise ValueError("the managed worktree branch changed during recovery")
    return _registration(project, target, branch)


def _branch_source(project: Path, branch: str, tip: str, *, legacy: bool = False) -> str:
    """Keep the durable source independent of the disposable checkout's registration."""
    common = _git_common_dir(project)
    if not common:
        raise ValueError("the managed worktree repository is unavailable")
    current, previous = _directory_keys(common)
    directory = previous if legacy else current
    return hashlib.sha256(f"{directory}:{branch}:{tip}".encode()).hexdigest()


def renew_binding(store: Any, row: dict[str, Any], target: Path, registration: str) -> None:
    """Promote proven directory identity. Never bless a different branch tip for future restoration."""
    project, _, branch = _location(store, row)
    source = row.get("managed_worktree_source")
    if source:
        tip = _git_command_output(target, "rev-parse", "--verify", "HEAD")
        if tip and source == _branch_source(project, branch, tip, legacy=True):
            source = _branch_source(project, branch, tip)
    if verified_worktree(store, row) != (target, registration):
        raise ValueError("the managed worktree changed during upgrade")
    store.bind_managed_worktree(row, target, registration, source=source, restored=True)


def _legacy_branch_matches(service: Any, request: Mapping[str, Any], project: Path, ref: str, tip: str) -> bool:
    """Before source digests existed, require both an earlier admitted use and Git's historical default."""
    actor = request["actor"]
    previous = service.store.previous_reply_turn(actor["session_id"])
    if (not previous or previous.get("status") != "completed" or previous.get("loopx_execution") is not True
            or previous.get("origin") != "native_loopx" or (previous.get("loopx_request") or {}).get("actor") != actor):
        return False
    used = parse_timestamp(previous.get("created_at"))
    log = _git_command_output(project, "reflog", "show", "-2", "--date=unix", "--format=%gD", ref)
    created = re.fullmatch(re.escape(ref) + r"@\{([0-9]{1,12})\}", log or "")
    if not created or not used or int(created[1]) >= int(used.timestamp()):
        return False
    upstream = _default_ref(project)
    if not upstream.startswith("refs/remotes/"):
        return False
    # rev-parse ref@{time} silently falls back to the oldest known ref when
    # its history was pruned. A real observation at or before creation is required.
    observed = _git_command_output(project, "reflog", "show", "-1", "--format=%H",
                                   "--before=@" + created[1], upstream)
    return observed == tip


def admit_idle_request(service: Any, session_id: str, agent_id: str) -> dict[str, Any]:
    """Recheck admission after any checkout repair, before processing any work."""
    request = service._request(session_id, agent_id, "preview")
    path = request["actor"].get("workspace_path")
    if isinstance(path, str) and path and not os.path.lexists(path):
        row = service.store.load_session(session_id) or {}
        if row.get("managed_agent_id") == agent_id:
            restore_missing_worktree(service, row)
    service.admit(request, maintain_worktree=True)
    return request


def restore_missing_worktree(service: Any, session: Mapping[str, Any]) -> None:
    """Recreate an absent checkout from its untouched, merged branch. Never adopt a replacement."""
    if not session.get("managed_worktree") or session.get("continue_goal") is not True:
        return
    project, target, branch = _location(service.store, session)
    if session["managed_worktree"] != str(target) or os.path.lexists(target):
        return
    sid = session["session_id"]
    with service.controller._session_adapter_lock(sid):
        row = service.store.load_session(sid)
        if (not row or row != session or target.resolve() != target or os.path.lexists(target)
                or _git_worktree_root(project) != project):
            raise ValueError("the managed worktree recovery source changed")
        request = service._request(sid, row["managed_agent_id"], "preview")
        evidence = {"missing_worktree": str(target)}
        if service.admit(request, repair=evidence).get("restore_worktree") is not True:
            raise ValueError("the managed Session cannot restore its worktree")
        ref = "refs/heads/" + branch
        tip = _git_command_output(project, "rev-parse", "--verify", ref + "^{commit}")
        if (not tip or not re.fullmatch(r"[a-f0-9]{40,64}", tip)
                or _git_command_output(project, "reflog", "show", "-2", "--format=%H", ref) != tip
                or _git_command_output(project, "merge-base", tip, _default_revision(project)) != tip):
            raise ValueError("the original managed worktree branch is unavailable or has local changes")
        source = _branch_source(project, branch, tip)
        if "managed_worktree_source" in row:
            matches = (row["managed_worktree_source"] == source
                       or row["managed_worktree_source"] == _branch_source(project, branch, tip, legacy=True))
        else:
            matches = _legacy_branch_matches(service, request, project, ref, tip)
        if not matches:
            raise ValueError("the managed worktree branch has no matching original source")
        registration = _add_checkout(project, target, branch, retained=tip)
        if service.admit(request, repair=evidence).get("restore_worktree") is not True:
            raise ValueError("the managed Session changed during worktree recovery")
        if (_registration(project, target, branch) != registration
                or _git_command_output(target, "rev-parse", "HEAD") != tip
                or _branch_source(project, branch, tip) != source):
            raise ValueError("the restored managed worktree changed")
        service.store.bind_managed_worktree(row, target, registration, source=source, restored=True)


def _repair_evidence(project: Path, guard: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "workspace_repair": {key: guard.get(key) for key in (
            "should_run", "effective_action", "workspace_repair_allowed", "workspace_guard")},
        "registered_repository": delivery_workspace_repository(capture_delivery_workspace(project)),
    }


def initial_executor_worktree(controller: Any, scope: Mapping[str, Any], executor: str) -> tuple[str, Path, str, str] | None:
    """Resolve an admitted peer checkout before opening a directory-bound thread.

    Called under the member creation lock only for a conditional new Session.
    Neither a client-supplied directory nor a registered peer alone permits Git IO.
    """
    from uuid import uuid4

    from ...agent_registry import load_goal_from_registry
    from .steward_commands import native_goal_source
    from .managed_goal_continuation import _should_run_guard, workspace_repair_decision
    from .steward_managed_mode import ManagedSessionTurn, _registered_goal_identity, registered_managed_session_identity

    gid, agent = scope["goal_id"], scope["managed_agent_id"]
    registry, root = native_goal_source(controller, gid)
    goal = _registered_goal_identity(load_goal_from_registry(registry, gid))
    if not goal or len(goal["registered_agents"]) < 2:
        return None
    sid = uuid4().hex
    project, target, branch = _location(controller.store, {**scope, "session_id": sid})
    guard = _should_run_guard(controller, goal_id=gid, agent_id=agent, allowed_reply_routes=(),
                              workspace=project, turn_host="oar")
    repair = workspace_repair_decision(
        ManagedSessionTurn(controller),
        {"session_id": sid, "goal_id": gid, "agent_id": agent, "workspace_path": str(project)},
        {**scope, "agent_id": executor, "executor_endpoint_id": executor, "adapter_kind": "oar_runtime"},
        guard, (), first=True,
    )
    if not repair:
        return None

    def admit() -> None:
        if (controller.closed.is_set() or controller.store.load_session(sid) is not None
                or native_goal_source(controller, gid) != (registry, root)):
            raise ValueError("the new managed Session is unavailable")
        result = registered_managed_session_identity(
            registry_path=registry, goal_id=gid, agent_id=agent, workspace=project,
            opening_worktree={"executor": executor, "session_id": sid,
                              "goal_instance_id": scope["goal_instance_id"], **_repair_evidence(project, repair)},
        )
        if result.get("prepare_worktree") is not True or result.get("channel_id") != scope["channel_id"]:
            raise ValueError("the managed Goal did not admit the initial checkout")

    admit()
    # No previous checkout can belong to a freshly allocated identity.
    registration = _add_checkout(project, target, branch)
    admit()
    tip = _git_command_output(target, "rev-parse", "HEAD")
    if not tip or _registration(project, target, branch) != registration:
        raise ValueError("the initial managed checkout changed")
    return sid, target, registration, _branch_source(project, branch, tip)


def rollback_unpublished_worktree(
    store: Any, scope: Mapping[str, Any], sid: str, checkout: tuple[Path, str, str],
) -> None:
    """Only for a confirmed closed, fresh thread under the member creation lock.

    Keep the branch. Never force removal or disturb an interrupted publication.
    Git's normal worktree removal alone does not protect ignored files.
    """
    def git(root: Path, *args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), "-c", "core.fsmonitor=false",
             "-c", "core.untrackedCache=false", *args],
            env=workspace_git_environment(), check=True, timeout=10, creationflags=no_console_creationflags(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ).stdout

    def unpublished() -> bool:
        # A partial record also counts as publication. Propagate other IO errors.
        try:
            (store.sessions_root / sid).lstat()
        except FileNotFoundError:
            return True
        return False

    try:
        project, target, branch = _location(store, {**scope, "session_id": sid})
        original, registration, source = checkout
        if target != original or _registration(project, target, branch) != registration:
            return
        if not unpublished():
            return
        tip = _git_command_output(target, "rev-parse", "--verify", "HEAD")
        if not tip or _branch_source(project, branch, tip) != source or tip != _default_revision(project):
            return
        # Skip-worktree and assume-unchanged entries can conceal local changes.
        if any(not row.startswith(b"H ") for row in git(target, "ls-files", "-v", "-z").split(b"\0") if row):
            return
        if git(target, "status", "--porcelain=v1", "-z", "--ignored", "--untracked-files=all", "--ignore-submodules=none"):
            return
        if (_registration(project, target, branch) != registration
                or _git_command_output(target, "rev-parse", "--verify", "HEAD") != tip
                or not unpublished()):
            return
        git(project, "worktree", "remove", "--", str(target))
        target.parent.rmdir()
    except (OSError, ValueError, subprocess.SubprocessError):
        # A lock, concurrent edit or ambiguous probe preserves the original error.
        return


def prepare_worktree(service: Any, actor: dict[str, Any], guard: dict[str, Any], *, enrolling: bool = False) -> dict[str, Any]:
    """A dry repair decision permits one checkout and a fresh admission, never a Turn."""
    from contextlib import suppress

    from ...chat.endpoint_catalog import OAR_CHAT_ADAPTER_KIND, OAR_MANAGED_UNRESTRICTED_AGENT_IDS

    sid, agent = actor["session_id"], actor["agent_id"]
    with service.controller._session_adapter_lock(sid):
        row = service.store.load_session(sid)
        if (not row or row.get("managed_agent_id") != agent or row.get("active_turn_id")
                or not enrolling and row.get("continue_goal") is not True):
            raise ValueError("the managed Session is no longer idle and enrolled")
        request = service._request(sid, agent, "preview")
        if request["actor"] != actor:
            raise ValueError("the managed Session changed during workspace admission")
        project, target, branch = _location(service.store, row)
        evidence = _repair_evidence(project, guard)
        if service.admit(request, repair=evidence).get("prepare_worktree") is not True:
            raise ValueError("the managed Session did not admit workspace repair")
        registration = _checkout(project, target, branch)
        service.admit(request, repair=evidence)
        tip = _git_command_output(target, "rev-parse", "HEAD")
        if not tip:
            raise ValueError("the original managed worktree branch is unavailable")
        replacement_adapter = None
        rotation_kwargs: dict[str, Any] = {}
        if (row.get("adapter_kind") == OAR_CHAT_ADAPTER_KIND
                and row.get("agent_id") in OAR_MANAGED_UNRESTRICTED_AGENT_IDS):
            model = row.get("requested_agent_model_id") or row.get("agent_model_id")
            effort = row.get("requested_agent_reasoning_effort") or row.get("agent_reasoning_effort")
            agent_cfg: dict[str, Any] = {
                **({"model": model} if model else {}),
                **({"reasoning_effort": effort} if effort else {}),
            }
            replacement_adapter = service.controller._start_adapter(
                agent_id=str(row["agent_id"]),
                work_dir=target,
                goal_id=row.get("goal_id"),
                objective=str(row.get("goal_id") or ""),
                resume_thread_id=None,
                project_coordination=True,
                managed_read_default=True,
                managed_agent_id=str(agent),
                agent_config=agent_cfg or None,
                oar_permission_mode="unrestricted_explicit",
            )
            old_thread = str(row["upstream_thread_id"])
            new_thread = str(replacement_adapter.upstream_thread_id)
            if new_thread != old_thread:
                rotation_kwargs["upstream_thread_id"] = new_thread
                rotation_kwargs["upstream_context_history"] = [
                    *(row.get("upstream_context_history") or []),
                    {"thread_id": old_thread, "manager_context_version": row.get("manager_context_version")},
                ]
                if row.get("handoff_acknowledged_thread_id") == old_thread:
                    rotation_kwargs["handoff_acknowledged_thread_id"] = new_thread
        try:
            service.store.bind_managed_worktree(
                row,
                target,
                registration,
                source=_branch_source(project, branch, tip),
                **rotation_kwargs,
            )
        except BaseException:
            if replacement_adapter is not None:
                with suppress(Exception):
                    replacement_adapter.close_session()
            raise
        if replacement_adapter is not None:
            with service.controller.lock:
                previous_adapter = service.controller.adapters.pop(sid, None)
                service.controller.adapters[sid] = replacement_adapter
            if previous_adapter is not None and previous_adapter is not replacement_adapter:
                with suppress(Exception):
                    previous_adapter.close_session()
        return dict(service._request(sid, agent, "preview")["actor"])
