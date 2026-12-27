from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple, cast

from hashlib import sha256
from pathlib import Path
import os
import re
import subprocess

from ...agent_registry import registered_agent_ids_for_goal
from ...repository_identity import (
    normalize_repository_identity,
    resolve_project_identity,
    workspace_git_environment,
)
from ..todos.contract import normalize_todo_claimed_by, normalize_todo_task_repository
from .delivery_workspace import (
    build_delivery_workspace_snapshot,
    normalize_delivery_workspace_snapshot,
    qualify_delivery_workspace_isolation,
)

AGENT_WORKSPACE_GUARD_SCHEMA_VERSION = "agent_workspace_guard_v1"
PEER_WRITE_ACTION_KINDS = {
    "fix",
    "implement",
    "rebuild",
    "repair",
    "writeback",
}


def _is_same_or_child_path(path: Path, root: Path) -> bool:
    try:
        current = path.expanduser().resolve()
        target = root.expanduser().resolve()
    except OSError:
        return False
    return current == target or target in current.parents


def _git_command(path: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    from ...extensions.process_runtime import no_console_creationflags

    try:
        return subprocess.run(
            ["git", "-C", str(path), *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            timeout=1.5,
            creationflags=no_console_creationflags(),
            env=workspace_git_environment(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_command_output(path: Path, *args: str) -> str | None:
    result = _git_command(path, *args)
    if result is None or result.returncode != 0:
        return None
    output = result.stdout.removesuffix("\n")
    return output or None


def _git_worktree_root(path: Path) -> Path | None:
    output = _git_command_output(path, "rev-parse", "--show-toplevel")
    if not output:
        return None
    try:
        root = Path(output).expanduser().resolve()
    except OSError:
        return None
    return root if _is_same_or_child_path(path, root) else None


class _GitWorktree(NamedTuple):
    root: Path
    common: Path
    linked: bool
    revision: str | None


def _git_worktree_facts(path: Path, *, include_head: bool = False) -> _GitWorktree | None:
    """Observe one checkout in a single process. Relative Git paths follow -C."""
    # --revs-only omits an unborn HEAD while keeping the directory records.
    revision_args = ("--revs-only", "HEAD") if include_head else ()
    output = _git_command_output(path, "rev-parse", "--show-toplevel", "--git-common-dir", "--git-dir", *revision_args)
    fields = output.split("\n") if output else []
    if len(fields) not in (3, 4) or not all(fields) or not Path(fields[0]).is_absolute():
        return None
    revision = fields[3] if len(fields) == 4 else None
    if revision is not None and (
        not include_head or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", revision)
    ):
        return None
    try:
        root, common, git_dir = ((path / field).resolve(strict=True) for field in fields[:3])
        if not path.resolve(strict=True).is_relative_to(root):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return _GitWorktree(root, common, git_dir != common, revision)


def _git_common_dir(root: Path) -> Path | None:
    facts = _git_worktree_facts(root)
    return facts.common if facts else None


def _git_origin(path: Path) -> tuple[str | None, bool]:
    """Return identity and proven absence. Only Git's missing-key result permits fallback."""
    result = _git_command(path, "config", "--get", "remote.origin.url")
    if result is None or result.returncode != 0:
        return None, result is not None and result.returncode == 1
    try:
        return normalize_repository_identity(result.stdout), False
    except ValueError:
        return None, False


def linked_goal_repository(goal: Path, candidate: Path) -> str | None:
    """Match the registered project in this Git checkout, including its subdirectory."""
    target, delivery = _git_worktree_facts(goal), _git_worktree_facts(candidate)
    if not target or not delivery or target.root == delivery.root or target.common != delivery.common:
        return None
    if goal.resolve().relative_to(target.root) != candidate.resolve().relative_to(delivery.root):
        return None
    return _git_origin(target.root)[0]


def _capture_local_goal_workspace(
    path: Path, *, local_goal_id: str | None, local_project_root: Path | None,
    peer_independent_worktree_required: bool, repository_source: str | None,
) -> dict[str, Any] | None:
    if peer_independent_worktree_required or not local_goal_id:
        return None
    if local_project_root is not None and not _is_same_or_child_path(
        path, local_project_root
    ):
        return None
    try:
        workspace_identity = resolve_project_identity(
            path,
            loopx_project_id=local_goal_id,
        )
    except ValueError:
        return None
    if not workspace_identity.startswith("loopx:"):
        return None
    return build_delivery_workspace_snapshot(
        workspace_identity=workspace_identity,
        identity_kind="local_goal",
        repository_source=repository_source or "goal_id_fallback",
        workspace_kind="local_goal_workspace",
        peer_independent_worktree_required=False,
    )


def _has_git_marker(path: Path, project: Path | None) -> bool:
    """Check the registered subtree without inheriting a containing checkout."""
    try:
        current = path.resolve()
        root = project.expanduser().resolve() if project else current
    except (OSError, RuntimeError, ValueError):
        return True
    return any(os.path.lexists(base / ".git") for base in (current, *current.parents) if base.is_relative_to(root))


def capture_delivery_workspace(
    current_path: Path | None = None,
    *,
    peer_independent_worktree_required: bool = False,
    local_goal_id: str | None = None,
    local_project_root: Path | None = None,
    repository_source: str | None = None,
    _layout_out: dict[Path, _GitWorktree] | None = None,
) -> dict[str, Any] | None:
    """Capture a compact, credential-free delivery workspace identity.

    Git deliveries bind to their canonical repository identity and, when HEAD
    exists, an opaque digest of its content-addressed revision. A registered local
    goal without an origin may instead bind to its stable LoopX goal identity. The
    snapshot intentionally excludes local paths, branch names and raw commits.
    """

    path = current_path or Path.cwd()
    # Keep plain directories on the root-only probe. A Git marker or a discovered
    # parent checkout requires a valid layout before any local fallback.
    if local_goal_id and not _has_git_marker(path, local_project_root) and _git_worktree_root(path) is None:
        return _capture_local_goal_workspace(
            path, local_goal_id=local_goal_id, local_project_root=local_project_root,
            peer_independent_worktree_required=peer_independent_worktree_required,
            repository_source=repository_source,
        )
    facts = _git_worktree_facts(path, include_head=True)
    if facts is None:
        return None
    if _layout_out is not None:
        _layout_out[path] = facts
    task_repository, origin_absent = _git_origin(path)
    if (
        origin_absent
        and not facts.linked
        and local_project_root is not None
        and facts.root == local_project_root.expanduser().resolve()
    ):
        return _capture_local_goal_workspace(
            path, local_goal_id=local_goal_id, local_project_root=local_project_root,
            peer_independent_worktree_required=peer_independent_worktree_required,
            repository_source=repository_source,
        )
    if not task_repository:
        return None
    workspace_revision_digest = (
        sha256(f"{task_repository}\0{facts.revision}".encode()).hexdigest()
        if facts.revision is not None
        else None
    )
    return build_delivery_workspace_snapshot(
        workspace_identity=task_repository,
        identity_kind="git_repository",
        repository_source=repository_source or "current_git_origin",
        workspace_kind="independent_git_worktree" if facts.linked else "canonical_checkout",
        peer_independent_worktree_required=peer_independent_worktree_required,
        workspace_revision_digest=workspace_revision_digest,
    )


def delivery_workspace_identity(value: Any) -> str | None:
    snapshot = normalize_delivery_workspace_snapshot(value)
    if snapshot is None:
        return None
    return str(snapshot["workspace_identity"])


def delivery_workspace_repository(value: Any) -> str | None:
    snapshot = normalize_delivery_workspace_snapshot(value)
    if snapshot is None or snapshot.get("identity_kind") != "git_repository":
        return None
    try:
        return normalize_todo_task_repository(snapshot.get("task_repository"))
    except (TypeError, ValueError):
        return None


def observe_goal_delivery_workspace_isolation(
    goal: dict[str, Any],
    selected_todo: dict[str, Any],
    *,
    project_asset: Mapping[str, Any] | None = None,
    captured_local_workspace: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Preview settlement's typed policy, without granting workspace admission.

    Observe the registered target so a foreign caller cwd cannot turn a local
    Goal into a Git task. Refresh still verifies the actual producing workspace.
    """
    from ..quota.selected_todo_projection import resolve_selected_todo_write_contract
    from ..quota.settlement_workspace_causality import (
        build_delivery_workspace_causality,
        uses_registered_verification_workspace,
    )

    goal_project_asset = goal.get("project_asset") if isinstance(goal, Mapping) else None
    raw_summaries = [
        goal.get("agent_todos") if isinstance(goal, Mapping) else None,
        project_asset.get("agent_todos") if isinstance(project_asset, Mapping) else None,
    ]
    if isinstance(goal_project_asset, Mapping) and goal_project_asset is not project_asset:
        raw_summaries.append(goal_project_asset.get("agent_todos"))
    causality_todo = resolve_selected_todo_write_contract(
        selected_todo,
        *raw_summaries,
    )
    causality = build_delivery_workspace_causality(causality_todo)
    if (causality or {}).get("requirement") == "not_required":
        return {}
    repo = goal.get("repo") or goal.get("project") or goal.get("root")
    goal_id = goal.get("goal_id") or goal.get("id")
    workspace = None
    if repo and goal_id and not selected_todo.get("task_repository"):
        root = Path(str(repo)).expanduser()
        if root.is_absolute():
            if (
                isinstance(captured_local_workspace, Mapping)
                and captured_local_workspace.get("goal_id") == str(goal_id)
                and captured_local_workspace.get("root") == str(root)
            ):
                workspace = captured_local_workspace.get("workspace")
            else:
                workspace = capture_delivery_workspace(
                    root, local_goal_id=str(goal_id), local_project_root=root,
                )
    policy = goal.get("workspace_guard_policy")
    policy = policy if isinstance(policy, dict) else {}
    explicit_requirement = policy.get("peer_independent_worktree_required")
    task_repository = selected_todo.get("task_repository")
    registered_verification = workspace is not None and uses_registered_verification_workspace(
        causality, task_repository=task_repository,
        explicit_peer_worktree_requirement=explicit_requirement,
    )
    workspace, required = qualify_delivery_workspace_isolation(
        workspace, multi_agent_goal=len(registered_agent_ids_for_goal(goal)) > 1,
        explicit_peer_worktree_requirement=False if registered_verification else explicit_requirement,
        task_repository=task_repository,
    )
    # The preview needs policy and kind, not a second producing-workspace receipt.
    return {
        "identity_kind": (workspace or {}).get("identity_kind"),
        "peer_independent_worktree_required": required,
        **({"registered_verification_workspace": True} if registered_verification else {}),
    }


def delivery_workspace_refresh_hint(isolation: dict[str, Any]) -> str:
    """Render observed policy; absent facts never certify a local Goal target."""
    if isolation.get("peer_independent_worktree_required") is True:
        return (
            "independent git worktree that produced the delivery; otherwise "
            "--delivery-workspace-path for that worktree"
        )
    if isolation.get("registered_verification_workspace") is True:
        return (
            "registered Goal workspace used for verification; otherwise "
            "--delivery-workspace-path for that workspace"
        )
    if isolation.get("identity_kind") == "local_goal":
        return (
            "registered local Goal target; when caller cwd differs, refresh with "
            "--delivery-workspace-path for the actual target; spend uses the "
            "recorded delivery workspace"
        )
    return "delivery_workspace; otherwise --delivery-workspace-path"


def build_delivery_workspace_guard(
    delivery_run: dict[str, Any],
    *,
    agent_id: str | None = None,
    current_path: Path | None = None,
) -> dict[str, Any] | None:
    """Validate quota accounting against its accountable delivery workspace.

    Legacy delivery runs without a snapshot return ``None`` so the existing
    selected-todo workspace guard remains the fail-closed fallback.
    """

    snapshot = (
        cast(dict[str, Any], delivery_run.get("delivery_workspace"))
        if isinstance(delivery_run.get("delivery_workspace"), dict)
        else {}
    )
    normalized_snapshot = normalize_delivery_workspace_snapshot(snapshot)
    if normalized_snapshot is None:
        return None
    if normalized_snapshot["identity_kind"] == "local_goal":
        return None
    task_repository = str(normalized_snapshot["task_repository"])

    current = capture_delivery_workspace(current_path)
    current_repository = delivery_workspace_repository(current) or ""
    current_workspace = str((current or {}).get("workspace_kind") or "")
    recorded_workspace = str(normalized_snapshot.get("workspace_kind") or "")
    peer_independent_worktree_required = bool(
        normalized_snapshot.get("peer_independent_worktree_required")
    )
    if not current:
        current_workspace = "not_git_worktree"
    elif current_repository != task_repository:
        current_workspace = "foreign_git_worktree"
    elif (
        recorded_workspace == "independent_git_worktree"
        and current_workspace != "independent_git_worktree"
    ):
        current_workspace = "canonical_checkout"
    elif (
        peer_independent_worktree_required
        and recorded_workspace != "independent_git_worktree"
    ):
        current_workspace = "delivery_not_recorded_from_independent_worktree"
    else:
        return None

    return {
        "schema_version": AGENT_WORKSPACE_GUARD_SCHEMA_VERSION,
        "source": "quota.spend_slot.delivery_workspace",
        "action": "return_to_delivery_worktree",
        "current_workspace": current_workspace,
        "required_workspace": (
            "accountable_delivery_independent_git_worktree"
            if recorded_workspace == "independent_git_worktree"
            or peer_independent_worktree_required
            else "accountable_delivery_git_checkout"
        ),
        "blocks_delivery": True,
        "agent_id": normalize_todo_claimed_by(agent_id),
        "repository_source": "delivery_run.delivery_workspace.task_repository",
        "task_repository": task_repository,
        "delivery_run_generated_at": delivery_run.get("generated_at"),
        "delivery_run_classification": delivery_run.get("classification"),
        "reason": (
            "quota spend workspace does not match the latest unspent accountable "
            "delivery workspace"
        ),
        "required_action": (
            "run quota spend-slot from the workspace that produced the latest "
            "unspent accountable delivery"
        ),
    }


def _peer_candidate_items(agent_todo_summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(agent_todo_summary, dict):
        return []
    for key in (
        "active_next_action_executable_items",
        "executable_backlog_items",
        "first_executable_items",
    ):
        items = agent_todo_summary.get(key)
        if isinstance(items, list) and items:
            return [item for item in items if isinstance(item, dict)]
    return []


def _peer_work_requires_isolated_workspace(
    workspace_guard_policy: Mapping[str, Any], candidate: Mapping[str, Any], *, local_goal_workspace: bool,
) -> bool:
    explicit = workspace_guard_policy.get("peer_independent_worktree_required")
    if explicit is not None:
        return explicit is True
    return not local_goal_workspace and peer_candidate_requires_worktree(candidate)


def peer_candidate_requires_worktree(candidate: Mapping[str, Any]) -> bool:
    """Identify possible repository work. Only a current workspace guard authorizes repair."""
    if str(candidate.get("task_class") or "").strip().lower() == "continuous_monitor":
        return False
    if candidate.get("required_write_scopes"):
        return True
    action_kind = str(candidate.get("action_kind") or "").strip().lower()
    if action_kind in PEER_WRITE_ACTION_KINDS or action_kind.startswith(
        tuple(f"{prefix}_" for prefix in PEER_WRITE_ACTION_KINDS)
    ):
        return True
    repository = candidate.get("task_repository")
    if candidate.get("task_class") != "advancement_task" or not candidate.get("todo_id"):
        return bool(isinstance(repository, str) and repository.strip())
    # Missing write declarations do not exempt accountable progress from
    # settlement. Use the same typed exceptions as refresh, including checks.
    from ..quota.settlement_workspace_causality import (
        build_delivery_workspace_causality,
        uses_registered_verification_workspace,
    )

    contract = build_delivery_workspace_causality(candidate)
    if not contract:
        return bool(repository)
    if contract["requirement"] == "not_required":
        return False
    return not uses_registered_verification_workspace(
        contract, task_repository=repository, explicit_peer_worktree_requirement=None,
    )


def observe_goal_local_workspace(
    goal: dict[str, Any],
    selected_todo: dict[str, Any] | None,
    allowed_write_scopes: list[str] | None = None,
    *,
    captured_out: dict[str, Any] | None = None,
    _layout_out: dict[Path, _GitWorktree] | None = None,
) -> dict[str, Any]:
    """Reuse the registered workspace identity and project its existing grants."""
    empty: dict[str, Any] = {}
    if not selected_todo or selected_todo.get("task_repository"):
        return empty
    repo = goal.get("repo") or goal.get("project") or goal.get("root")
    goal_id = goal.get("goal_id") or goal.get("id")
    if not repo or not goal_id:
        return empty
    root = Path(str(repo)).expanduser()
    if not root.is_absolute():
        return empty
    snapshot = capture_delivery_workspace(
        root, local_goal_id=str(goal_id), local_project_root=root, _layout_out=_layout_out,
    )
    if captured_out is not None:
        captured_out.clear()
        captured_out.update({
            "root": str(root),
            "goal_id": str(goal_id),
            "workspace": snapshot,
        })
    if not snapshot or snapshot.get("identity_kind") != "local_goal":
        return empty
    boundary = goal.get("coordination") or {}
    raw_scopes = boundary.get("write_scope") if isinstance(boundary, dict) else None
    scopes = allowed_write_scopes if allowed_write_scopes is not None else raw_scopes
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        return empty
    from ..quota.settlement_workspace_causality import project_goal_write_scopes

    # Physical identity is resolved above. Scope authority stays relative to the
    # registered spelling, including an explicit symlink alias of that root.
    return {"workspace": snapshot, **project_goal_write_scopes(str(root), scopes)}


def workspace_guard_missing_task_repository(
    guard: Mapping[str, object] | None,
) -> bool:
    """Return whether the workspace guard fired only on a Goal-repo fallback."""
    return (
        isinstance(guard, Mapping)
        and guard.get("current_workspace") == "foreign_git_worktree"
        and guard.get("repository_source") == "goal.repo"
        and not guard.get("task_repository")
    )


def repository_execution_holds(
    goal: dict[str, Any], agent_id: str, candidates: list[dict[str, Any]], workspace: Path,
) -> set[str]:
    """Narrow a fresh offer without changing ownership, history or settlement recovery."""
    identity = {"agent_id": agent_id, "registered_agents": registered_agent_ids_for_goal(goal)}
    return {row["todo_id"] for row in candidates if build_agent_workspace_guard(
        goal, identity, selected_todo=row, current_path=workspace,
    )}


def build_agent_workspace_guard(
    goal: dict[str, Any],
    agent_identity: dict[str, Any] | None,
    *,
    agent_todo_summary: dict[str, Any] | None = None,
    selected_todo: dict[str, Any] | None = None,
    current_path: Path | None = None,
    local_workspace: dict[str, Any] | None = None,
    captured_out: dict[str, Any] | None = None,
    allowed_write_scopes: list[str] | None = None,
    project_asset: Mapping[str, Any] | None = None,
    raw_agent_todo_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    # Only this admission may use the layout observed for its registered target.
    # Keep raw Git facts out of the packet and recheck on the next call.
    layouts: dict[Path, _GitWorktree] = {}
    if captured_out is not None:
        local_workspace = observe_goal_local_workspace(
            goal, selected_todo, allowed_write_scopes, captured_out=captured_out, _layout_out=layouts,
        )
    if not isinstance(agent_identity, dict):
        return None
    workspace_guard_policy = (
        cast(dict[str, Any], goal.get("workspace_guard_policy"))
        if isinstance(goal.get("workspace_guard_policy"), dict)
        else {}
    )
    if len(agent_identity.get("registered_agents") or []) <= 1:
        return None
    current_path = current_path or Path.cwd()
    candidate = (
        selected_todo
        if isinstance(selected_todo, dict) and selected_todo
        else next(iter(_peer_candidate_items(agent_todo_summary)), {})
    )
    if candidate:
        from ..quota.selected_todo_projection import resolve_selected_todo_write_contract

        goal_project_asset = goal.get("project_asset") if isinstance(goal, Mapping) else None
        candidate = resolve_selected_todo_write_contract(
            candidate,
            goal.get("agent_todos") if isinstance(goal, Mapping) else None,
            project_asset.get("agent_todos") if isinstance(project_asset, Mapping) else None,
            goal_project_asset.get("agent_todos") if isinstance(goal_project_asset, Mapping) else None,
            raw_agent_todo_summary,
        ) or candidate
    local = (
        local_workspace
        if local_workspace is not None
        else observe_goal_local_workspace(goal, candidate, _layout_out=layouts)
    )
    # Local declarations are relative to the registered Goal target, not the
    # caller cwd. Causal accounting still names the actual delivery workspace.
    local_admitted = (local.get("workspace") or {}).get("identity_kind") == "local_goal"
    if not _peer_work_requires_isolated_workspace(
        workspace_guard_policy, candidate, local_goal_workspace=local_admitted,
    ):
        return None
    task_repository = normalize_todo_task_repository(candidate.get("task_repository"))
    current_workspace = ""
    repository_source = "goal.repo"
    if task_repository:
        repository_source = "selected_todo.task_repository"
        current = _git_worktree_facts(current_path)
        if current is None:
            current_workspace = "not_git_worktree"
        elif _git_origin(current_path)[0] != task_repository:
            current_workspace = "foreign_git_worktree"
        elif not current.linked:
            current_workspace = "canonical_checkout"
    else:
        repo_value = goal.get("repo") or goal.get("project") or goal.get("root")
        if not repo_value:
            return None
        repo_path = Path(str(repo_value)).expanduser()
        if not repo_path.is_absolute():
            return None
        current = layouts.get(current_path) or _git_worktree_facts(current_path)
        if current is None:
            current_workspace = (
                "canonical_checkout" if _is_same_or_child_path(current_path, repo_path)
                else "not_git_worktree"
            )
        else:
            canonical = current if current_path == repo_path else (
                layouts.get(repo_path) or _git_worktree_facts(repo_path)
            )
            # An independent linked worktree can live below the Goal checkout.
            if canonical and current.root == canonical.root:
                current_workspace = "canonical_checkout"
            elif not canonical or current.common != canonical.common:
                current_workspace = "foreign_git_worktree"
    if not current_workspace:
        return None
    required_action = (
        "create or switch to an independent git worktree/branch for this peer lane, "
        "then rerun quota should-run with the same --agent-id before editing files"
    )
    if not task_repository and current_workspace == "foreign_git_worktree":
        required_action = (
            "if this Todo intentionally targets the current repository, run loopx todo update "
            "--task-repository <credential-free-git-identity>; otherwise create or switch "
            "to an independent worktree of the Goal repository; then rerun quota "
            "should-run with the same --agent-id before editing files"
        )
    payload = {
        "schema_version": AGENT_WORKSPACE_GUARD_SCHEMA_VERSION,
        "source": "quota.should-run",
        "action": "move_to_independent_worktree",
        "current_workspace": current_workspace,
        "required_workspace": "independent_git_worktree",
        "blocks_delivery": True,
        "agent_id": agent_identity.get("agent_id"),
        "repository_source": repository_source,
        "reason": (
            "peer delivery with repository writes is not running from an independent "
            "worktree; normal delivery must move before repository edits"
        ),
        "required_action": required_action,
    }
    if task_repository:
        payload["task_repository"] = task_repository
    return payload
