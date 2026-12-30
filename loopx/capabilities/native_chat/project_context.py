"""Filesystem observations for the shared project conversation owner.

Only explicitly configured Chat workspace roots are eligible.
Each use observes the
roots again, so a missing root or retargeted symlink cannot retain a Session's grant.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from collections.abc import Callable, Mapping, Sequence

from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ...presentation.answer_instruction import conversation_answer_instruction

if TYPE_CHECKING:
    from ...chat.store import ChatSessionStore


PROJECT_CONVERSATION_OBJECTIVE = (
    "Have an ordinary conversation about the selected workspace. Preserve this "
    "Session's context. The workspace grant permits reading only; it does not "
    "authorize edits, a LoopX Goal, scheduling, delegation or portfolio discovery. "
    "Do not create an implicit Goal or borrow the global manager identity."
)

PROJECT_WORK_OBJECTIVE = (
    "Carry out the owner's explicit requests in the selected workspace, preserving "
    "this Session's context. The explicit workspace write grant permits bounded "
    "file edits and project workflows. Read and follow the workspace AGENTS.md "
    "and applicable project skills. Use existing typed owners for durable state; "
    "do not bypass material authority, intake, ranking or readback gates. The grant "
    "does not create a LoopX Goal, scheduling, delegation or portfolio access. "
    "Do not create an implicit Goal or borrow the global manager identity."
)

_ISOLATED_WORK_GUIDANCE = (
    "System temporary directories are outside this workspace-only grant; shell "
    "here-documents can fail before the intended file write. Prefer the patch "
    "tool or direct file writes inside the granted workspace. For dependent "
    "steps, inspect the preceding tool result and exit code, then read back the "
    "required artifact before starting the next step. Awaiting a tool call does "
    "not mean its command succeeded. If a prerequisite fails, repair and verify "
    "it before continuing; keep independent work separate."
)


def _is_too_wide_root(canonical: Path) -> bool:
    if canonical == canonical.parent:
        return True
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    if home is not None and canonical == home:
        return True
    return False


def load_dynamic_scan_roots(scan_roots_file: Path | None) -> list[tuple[Path, Path]]:
    """Read Workbench-managed extra project directories from an explicitly configured file.

    Returns (declared, canonical) pairs for existing directories while rejecting
    relative paths and overly broad roots (filesystem root or home directory).
    """
    if scan_roots_file is None or not scan_roots_file.is_file():
        return []
    try:
        parsed = json.loads(scan_roots_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    seen: set[Path] = set()
    roots: list[tuple[Path, Path]] = []
    for item in parsed:
        if not isinstance(item, str) or not item.strip():
            continue
        declared = Path(item.strip())
        if not declared.is_absolute():
            continue
        try:
            canonical = declared.resolve(strict=True)
            if not canonical.is_dir() or _is_too_wide_root(canonical) or canonical in seen:
                continue
        except (OSError, RuntimeError):
            continue
        seen.add(canonical)
        roots.append((declared, canonical))
    return roots


def goal_workspace_labels(directories: Sequence[Path]) -> dict[Path, str]:
    """Owner-facing names for workspace directories, without checkout paths.

    A directory is named by its own name; parent names are added, one at a
    time, only while two different directories would otherwise read the same.
    The filesystem anchor is never shown.
    """

    unique = list(dict.fromkeys(directories))
    parts = {path: path.parts[1:] if path.anchor else path.parts for path in unique}
    depth = dict.fromkeys(unique, 1)
    while True:
        labels = {path: "/".join(parts[path][-depth[path]:]) or str(path) for path in unique}
        readers: dict[str, list[Path]] = {}
        for path, label in labels.items():
            readers.setdefault(label, []).append(path)
        ambiguous = [path for group in readers.values() if len(group) > 1
                     for path in group if depth[path] < len(parts[path])]
        if not ambiguous:
            return labels
        for path in ambiguous:
            depth[path] += 1


def resolve_workspace_roots(
    base_roots: Sequence[Path],
    scan_roots_file: Path | None,
) -> tuple[Path, ...]:
    """Merge static workspace roots with dynamically registered Workbench roots."""
    if scan_roots_file is None:
        return tuple(base_roots)
    seen: set[Path] = set()
    merged: list[Path] = []
    for root in base_roots:
        if root not in seen:
            seen.add(root)
            merged.append(root)
    for _declared, canonical in load_dynamic_scan_roots(scan_roots_file):
        if canonical not in seen:
            seen.add(canonical)
            merged.append(canonical)
    return tuple(merged)


class ChatProjectContexts:
    def __init__(self, roots: list[Path], *, workspace_grant: str = "workspace_write",
                 filesystem_scope: str = "host_default",
                 scan_roots_file: Path | None = None) -> None:
        if workspace_grant not in {"workspace_read", "workspace_write"}:
            raise ValueError("unsupported project workspace grant")
        self.workspace_grant = workspace_grant
        if filesystem_scope not in {"host_default", "workspace_only"}:
            raise ValueError("unsupported project filesystem scope")
        self.filesystem_scope = filesystem_scope
        # Remember the owner's spelling as well as its initial canonical target.
        # A later symlink retarget must not redirect an accepted Session.
        self.roots = [(root.expanduser().absolute(), root.expanduser().resolve()) for root in roots]
        self.scan_roots_file = scan_roots_file.expanduser().resolve() if scan_roots_file is not None else None
        self.conversation_bindings: Any | None = None

    def available(self) -> list[dict[str, str]]:
        contexts = {}
        all_roots = [*self.roots, *load_dynamic_scan_roots(self.scan_roots_file)]
        for declared, canonical in all_roots:
            try:
                if not declared.is_dir() or declared.resolve() != canonical:
                    continue
            except (OSError, RuntimeError):
                continue
            ref = hashlib.sha256(str(canonical).encode("utf-8")).hexdigest()[:24]
            contexts[ref] = {"kind": "project_workspace", "project_ref": ref,
                             "workspace_path": str(canonical), "audience": "local_owner",
                             "grant": self.workspace_grant,
                             **({"filesystem_scope": "workspace_only"}
                                if self.filesystem_scope == "workspace_only" else {})}
        return list(contexts.values())

    def resolve(self, project_ref: str, *, session_context: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            result: dict[str, Any] = effect_runtime_result("collaboration.project.context", {
                "project_ref": project_ref, "available": self.available(),
                **({"session_context": session_context} if session_context is not None else {}),
            })
            return result
        except EffectRuntimeRejected as exc:
            raise ValueError(str(exc)) from exc

    def session_context(self, session: dict[str, Any]) -> dict[str, Any]:
        steward = session.get("steward_context")
        if isinstance(steward, dict):
            if self.conversation_bindings is None:
                raise ValueError("bound steward authority is unavailable")
            selected = self.conversation_bindings.steward_runtime_context(steward, session=session)
            return self.runtime_context(session, selected)
        saved = session.get("project_context")
        if not isinstance(saved, dict) or session.get("goal_id") is not None:
            raise ValueError("invalid ordinary project Session")
        if saved.get("audience") in {"bound_owner", "bound_group"}:
            if self.conversation_bindings is None:
                raise ValueError("bound project conversation authority is unavailable")
            selected = self.conversation_bindings.session_context(saved, session=session)
        else:
            selected = self.resolve(str(saved.get("project_ref") or ""), session_context=saved)
        return self.runtime_context(session, selected)

    @staticmethod
    def runtime_context(session: dict[str, Any], selected: dict[str, Any]) -> dict[str, Any]:
        """Adapt an already verified Core selection; never repeat provider IO under its fence."""
        if session.get("steward_context") is not None:
            if session.get("goal_id") != "loopx-manager" or session.get("channel_id") != selected["channel_id"]:
                raise ValueError("steward audience mismatch")
            from ...chat.manager import MANAGER_AGENT_OBJECTIVE
            return {"project": Path(selected["context"]["workspace_path"]), "objective": MANAGER_AGENT_OBJECTIVE,
                    "title": "Steward"}
        if session.get("goal_id") is not None or session.get("channel_id") != selected["channel_id"]:
            raise ValueError("project conversation channel mismatch")
        objective = PROJECT_WORK_OBJECTIVE if selected["context"]["grant"] == "workspace_write" else PROJECT_CONVERSATION_OBJECTIVE
        if (selected["context"]["grant"] == "workspace_write"
                and selected["context"].get("filesystem_scope") == "workspace_only"):
            objective += " " + _ISOLATED_WORK_GUIDANCE
        return {"project": Path(selected["context"]["workspace_path"]),
                "objective": objective + " " + conversation_answer_instruction(),
                "title": Path(selected["context"]["workspace_path"]).name}

    def open_bound(
        self, binding_id: str, source: dict[str, Any], *, executor: str, channel_id: str | None,
        manager_executor_allocation: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.conversation_bindings is None:
            raise ValueError("bound conversation authority is unavailable")
        selected = self.conversation_bindings.resolve(binding_id=binding_id, **source)
        binding = selected["binding"]
        if binding["executor_endpoint_id"] != executor:
            alloc = manager_executor_allocation if isinstance(manager_executor_allocation, Mapping) else {}
            eligible = alloc.get("eligible_endpoints")
            flexible_primary_ok = (
                binding.get("context_kind") == "steward"
                and binding.get("audience", "owner") != "group"
                and binding.get("executor_endpoint_id") in {"antigravity", "codex"}
                and executor in {"antigravity", "codex"}
                and alloc.get("schema_version") == "manager_executor_allocation_v0"
                and alloc.get("selection_policy") == "flexible"
                and alloc.get("allocation_reason") == "flexible_primary_available"
                and alloc.get("executor_endpoint_source") == "flexible_pool"
                and alloc.get("available") is True
                and alloc.get("configured_endpoint") == executor
                and alloc.get("executor_endpoint") == executor
                and isinstance(alloc.get("configuration_revision"), str)
                and bool(alloc.get("configuration_revision"))
                and isinstance(eligible, list)
                and set(eligible) == {"antigravity", "codex"}
            )
            if not flexible_primary_ok:
                raise ValueError("executor does not match the conversation grant")
        if channel_id is not None and channel_id != selected["channel_id"]:
            raise ValueError("bound conversation channel mismatch")
        steward = binding["context_kind"] == "steward"
        session = {"goal_id": "loopx-manager" if steward else None, "channel_id": selected["channel_id"],
                   "project_context": None if steward else selected["context"],
                   "steward_context": selected["context"] if steward else None}
        # This is a construction plan, not a canonical Session yet. Subsequent
        # input/recovery validates the stored identity against a fresh binding.
        return {**session, **self.runtime_context(session, selected)}

    @staticmethod
    def initialize_bound_scope(store: ChatSessionStore, session: dict[str, Any], *,
                               runtime_root: Path | None = None) -> dict[str, Any]:
        steward = session.get("steward_context")
        if not steward:
            return session
        from ...chat.manager_context import manager_authorization_scope_id
        return store.update_session(session["session_id"], manager_authorization_scope_id=manager_authorization_scope_id(
            steward["goal_ids"], runtime_root=runtime_root or store.root.parent, channel_id=session["channel_id"]))


def coordination_runtime_root(registry_path: Path | None, chat_root: Path) -> Path:
    """Registered work/inboxes follow the registry; Chat keeps its own storage.

    A Chat storage override must not create another Goal/Agent inbox authority.
    Fixtures and ordinary project Chat without a registry keep their local root.
    """
    if registry_path is None or not registry_path.exists():
        return chat_root
    from ...control_plane.projects.registry_codec import load_project_registry
    from ...paths import resolve_runtime_root
    # Reading the registered storage root is lifecycle metadata observation.
    # Session/Turn admission still enforces the runtime profile and Goal lifetime.
    registry = load_project_registry(registry_path)
    return resolve_runtime_root(registry, registry_path=registry_path) if registry.get("common_runtime_root") else chat_root


def goal_runtime_root_override(registry: Mapping[str, object], fallback: Path | str | None) -> str | None:
    """Use Chat storage as a fallback for a registry without its own routing."""
    if registry.get("common_runtime_root") or registry.get("registry_role") == "global-local":
        return None
    return str(fallback) if fallback is not None else None


class GoalSourceController(Protocol):
    @property
    def registry_path(self) -> Path | None: ...

    @property
    def coordination_runtime_root(self) -> Path: ...


def native_goal_source(controller: GoalSourceController, goal_id: str) -> tuple[Path, Path]:
    """Resolve the registered Goal source for native Chat and managed work."""
    from ...control_plane.projects.registry_codec import load_project_registry
    from ...control_plane.runtime.runtime_projection_route import resolve_goal_source_runtime_route

    registry_path = controller.registry_path
    if registry_path is None:
        raise ValueError("the native Goal registry is unavailable")
    registry = load_project_registry(registry_path)
    route = resolve_goal_source_runtime_route(
        registry_path=registry_path, goal_id=goal_id, registry=registry,
        runtime_root_override=goal_runtime_root_override(registry, controller.coordination_runtime_root),
    )
    return Path(route["source_registry"]), Path(route["source_runtime_root"])


def validate_project_native_executor(agent_id: str, project_context: Mapping[str, object]) -> None:
    if agent_id == "codex":
        return
    if project_context.get("filesystem_scope") == "workspace_only":
        raise ValueError("the selected executor cannot enforce workspace-only filesystem access")
    if project_context.get("grant") == "workspace_write":
        if agent_id == "antigravity" and project_context.get("audience") == "bound_owner":
            return
        raise ValueError("the selected executor cannot enforce workspace write authorization")


def validate_project_executor_scope(
    agent_id: str,
    project_context: Mapping[str, object],
    capabilities: Callable[[], list[dict[str, object]]],
    capability: Mapping[str, object] | None = None,
) -> None:
    validate_project_native_executor(agent_id, project_context)
    if project_context.get("grant") != "workspace_read":
        return
    selected = capability or next(
        (row for row in capabilities() if row["agent_id"] == agent_id), None
    )
    if selected is None:
        raise ValueError(f"unknown Agent endpoint: {agent_id}")
    if selected.get("trust_scope") != "read_only":
        raise ValueError(
            "the selected Agent cannot enforce a read-only project workspace"
        )
