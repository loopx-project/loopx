"""Source/receipt I/O only; checkpoint_read_context.ts owns decision semantics."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
import hashlib
import importlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from ..quota.settlement import SettlementIdentity

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "cross_runtime_lock_witness": ("...file_lock", "cross_runtime_lock_witness"),
    "exclusive_cross_runtime_file_lock": ("...file_lock", "exclusive_cross_runtime_file_lock"),
    "load_index": ("...history", "load_index"),
    "load_registry": ("...history", "load_registry"),
    "resolve_runtime_root": ("...paths", "resolve_runtime_root"),
    "atomic_write_json": ("...registry", "atomic_write_json"),
    "validate_goal_id_path_segment": ("...runtime", "validate_goal_id_path_segment"),
    "legacy_coordination_todo_lock_path": (
        "..coordination.legacy_writer_fence",
        "legacy_coordination_todo_lock_path",
    ),
    "shadow_maintenance_lock_target": ("..coordination.shadow_management", "shadow_maintenance_lock_target"),
    "require_shadow_primary_write_allowed": (
        "..coordination.shadow_management",
        "require_shadow_primary_write_allowed",
    ),
    "effect_runtime_result": ("..effect_runtime", "effect_runtime_result"),
    "EffectRuntimeRejected": ("..effect_runtime", "EffectRuntimeRejected"),
    "quota_accounting_admission": ("..quota.accounting_admission", "quota_accounting_admission"),
    "SettlementIdentity": ("..quota.settlement", "SettlementIdentity"),
    "read_heartbeat_settlement": ("..quota.settlement", "read_heartbeat_settlement"),
    "parse_todo_source": ("..todos.active_state_todo_parser", "parse_todo_source"),
    "find_todo_source_regions": ("..todos.machine_region", "find_todo_source_regions"),
    "split_state_frontmatter": (".active_state_metadata", "split_state_frontmatter"),
    "latest_agent_vision_from_runs": (".goal_frontier", "latest_agent_vision_from_runs"),
}


def _resolve_lazy(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve_lazy(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class CheckpointReadContextRejected(ValueError):
    def __init__(self, result: Mapping[str, object]) -> None:
        super().__init__(str(result["error"]))
        self.code = result["error_code"]
        self.payload: dict[str, object] = {"checkpoint_read_context": dict(result)}


def _checkpoint_effect(method: str, request: dict[str, object]) -> object:
    try:
        # The complete Goal prose and archived Todo basis can exceed the 2 MiB
        # RPC wire. Only this locked local checkpoint path opts into the exact,
        # digest-bound same-UID snapshot transport; default effects stay bounded.
        return _resolve_lazy("effect_runtime_result")(method, request, large_local_snapshot=True)
    except _resolve_lazy("EffectRuntimeRejected") as error:
        raise CheckpointReadContextRejected({
            "ok": False,
            "error": str(error),
            "error_code": error.diagnostic_code,
            "reread_required": False,
        }) from error


def _resolve(runtime_root: Path, **request: object) -> dict[str, object]:
    result = _checkpoint_effect("goal.checkpoint_read_context.resolve", {
        "runtime_root": str(runtime_root.resolve()),
        **request,
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint read context result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def _receipt_path(root: Path, identity: SettlementIdentity) -> Path:
    digest = hashlib.sha256(identity.effect_id.encode()).hexdigest()
    return root / "goals" / identity.goal_id / "checkpoint-contexts" / f"{digest}.json"


def require_complete_checkpoint_index(index: Path) -> None:
    """Framing check before replay too; typed settlement validates the rows."""
    try:
        with index.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size <= 0:
                return
            handle.seek(-1, os.SEEK_END)
            trailing = handle.read(1)
    except FileNotFoundError:
        return
    if trailing != b"\n":
        raise CheckpointReadContextRejected({
            "ok": False,
            "error_code": "checkpoint_commit_unknown",
            "reread_required": False,
            "error": "checkpoint index has an incomplete tail; inspect the original Turn before retrying",
        })


@contextmanager
def _source_guard(root: Path, goal_id: str, state_file: Path) -> Iterator[None]:
    """Caller holds runs/index first. Match promotion's M -> Todo -> state order.

    M prevents source cutover; it does not exclude canonical provider commits.
    The native commit additionally fences the real provider through its append.
    Do not run projection sync or a new state mutation inside this guard.
    """
    with ExitStack() as locks:
        lock_fn = _resolve_lazy("exclusive_cross_runtime_file_lock")
        for target in (
            _resolve_lazy("shadow_maintenance_lock_target")(root, goal_id),
            _resolve_lazy("legacy_coordination_todo_lock_path")(runtime_root=root, goal_id=goal_id),
            state_file,
        ):
            locks.enter_context(lock_fn(target, operation="checkpoint-read-context"))
        _resolve_lazy("require_shadow_primary_write_allowed")(root, goal_id)
        yield


def _local_source_facts(
    root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    text = state_file.read_text(encoding="utf-8")
    metadata, body = _resolve_lazy("split_state_frontmatter")(text)
    lines = body.splitlines()
    regions = _resolve_lazy("find_todo_source_regions")(lines)
    owned = {i for region in regions for i in range(region.start, region.end)}
    prose = "\n".join(line for i, line in enumerate(lines) if i not in owned).strip()
    active, archived, _ = _resolve_lazy("parse_todo_source")(text)
    todos = [*active["user"], *active["agent"], *archived]
    runs, _ = _resolve_lazy("load_index")(root / "goals" / identity.goal_id / "runs" / "index.jsonl")
    runs = [
        run
        for run in runs
        if (
            run.get("goal_ref") == dict(goal_ref)
            if goal_ref is not None
            else "goal_ref" not in run
        )
    ]
    newest = [
        run
        for _, run in sorted(
            enumerate(runs),
            key=lambda pair: (str(pair[1].get("generated_at") or ""), pair[0]),
            reverse=True,
        )
    ]
    return {
        "todos": todos,
        "frontmatter": metadata,
        "goal_prose": prose,
        "acceptance": None,
        "agent_vision": _resolve_lazy("latest_agent_vision_from_runs")(newest, goal_id=identity.goal_id, agent_id=identity.agent_id),
        "source": {
            "state_file": str(state_file.resolve()),
            "runtime_root": str(root.resolve()),
            "authority": "legacy_markdown",
        },
    }


def read_checkpoint_context(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str,
    agent_id: str,
    todo_id: str | None,
    turn_instance_id: str,
    replan_obligation_id: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    dependency_todo_ids: list[str] | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    # Local import avoids a cycle with refresh-state's persistence adapter.
    from ...state_refresh import resolve_goal_state, registered_agents_for_goal

    goal_id = _resolve_lazy("validate_goal_id_path_segment")(goal_id)
    registry = _resolve_lazy("load_registry")(registry_path)
    root = _resolve_lazy("resolve_runtime_root")(registry, runtime_root_override, registry_path=registry_path)
    goal, _, path = resolve_goal_state(
        registry=registry,
        goal_id=goal_id,
        project_override=project,
        state_file_override=state_file,
    )
    if agent_id not in registered_agents_for_goal(goal):
        raise ValueError("checkpoint-context requires a registered Agent")
    with _resolve_lazy("quota_accounting_admission")(
        runtime_root=root,
        registry_path=registry_path,
        goal_id=goal_id,
        goal_ref=goal_ref,
        operation="checkpoint-context",
        handoff_legacy_index=True,
    ) as source_admission:
        require_complete_checkpoint_index(root / "goals" / goal_id / "runs" / "index.jsonl")
        readback = _resolve_lazy("read_heartbeat_settlement")(
            root,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            replan_obligation_id=replan_obligation_id,
            registry_path=registry_path,
            goal_ref=goal_ref,
            source_admission=source_admission,
            borrow_source_admission=source_admission is not None,
        )
        if readback is None or readback.identity.value is None or readback.writeback_run is None:
            raise ValueError("checkpoint-context requires the original committed Turn writeback")
        identity = readback.identity.value
        with _source_guard(root, goal_id, path):
            result = _resolve(
                root,
                phase="read",
                identity=identity.as_dict(),
                prior=readback.writeback_run,
                writeback_committed=readback.writeback.failure is None,
                quota_spend_committed=readback.spend_run is not None or readback.spend_event is not None,
                semantic_replan_guard=readback.semantic_replan_guard,
                read_context_id=uuid4().hex,
                dependency_todo_ids=dependency_todo_ids or [],
                facts=_local_source_facts(root, registry_path, path, identity, goal_ref),
            )
            raw_receipt = result.pop("receipt")
            receipt = dict(raw_receipt) if isinstance(raw_receipt, Mapping) else {}
            _resolve_lazy("atomic_write_json")(_receipt_path(root, identity), receipt)
    return {
        **result,
        "read_context_id": receipt["read_context_id"],
        "settlement_identity": identity.as_dict(),
        "instructions": "Read this basis and judge the direction again. Echo read_context_id as "
        "--checkpoint-read-context in the checkpoint-only refresh for this exact Turn. "
        "A new checkpoint-context read replaces this receipt; do not run parallel confirmations "
        "for the same Turn. On stale/replaced context, reread and rejudge; do not repeat task mutations or spend.",
    }


@contextmanager
def checkpoint_commit_guard(
    *,
    runtime_root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    read_context_id: str | None,
    goal_ref: Mapping[str, object] | None = None,
) -> Iterator[dict[str, object]]:
    """Capture/preview under source locks. The native save repeats the check
    under the real provider fence; this preliminary check is not the commit."""
    with _source_guard(runtime_root, identity.goal_id, state_file):
        try:
            receipt: object = json.loads(_receipt_path(runtime_root, identity).read_text(encoding="utf-8"))
        except FileNotFoundError:
            receipt = None
        result = _resolve(
            runtime_root,
            phase="check",
            identity=identity.as_dict(),
            read_context_id=read_context_id,
            receipt=receipt,
            facts=_local_source_facts(
                runtime_root,
                registry_path,
                state_file,
                identity,
                goal_ref,
            ),
        )
        yield result


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def commit_checkpoint_run(
    *,
    runtime_root: Path,
    registry_path: Path,
    state_file: Path,
    identity: SettlementIdentity,
    refresh_retry: Mapping[str, object],
    record: Mapping[str, object],
    index_record: Mapping[str, object],
    markdown: str,
    goal_ref: Mapping[str, object] | None = None,
    source_admission: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Handoff the held locks and parsed bytes to one native save operation."""
    root = runtime_root.resolve()
    index = root / "goals" / identity.goal_id / "runs" / "index.jsonl"
    targets = (
        index,
        _resolve_lazy("shadow_maintenance_lock_target")(root, identity.goal_id),
        _resolve_lazy("legacy_coordination_todo_lock_path")(runtime_root=root, goal_id=identity.goal_id),
        state_file,
    )
    lock_witness = _resolve_lazy("cross_runtime_lock_witness")
    result = _checkpoint_effect("goal.checkpoint_read_context.commit", {
        "runtime_root": str(root),
        "state_file": str(state_file.resolve()),
        "identity": identity.as_dict(),
        "locks": [lock_witness(target) for target in targets],
        "state_sha256": _file_sha256(state_file),
        "index_sha256": _file_sha256(index),
        "facts": _local_source_facts(
            root,
            registry_path,
            state_file,
            identity,
            goal_ref,
        ),
        "refresh_retry": dict(refresh_retry),
        "record": dict(record),
        "index_record": dict(index_record),
        "markdown": markdown,
        **({"goal_ref": dict(goal_ref)} if goal_ref is not None else {}),
        **(
            {"source_admission": dict(source_admission)}
            if source_admission is not None
            else {}
        ),
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint commit result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def inspect_checkpoint_replay(
    runtime_root: Path,
    goal_id: str,
    prior: Mapping[str, object],
) -> dict[str, object] | None:
    checkpoint = prior.get("vision_checkpoint")
    if not isinstance(checkpoint, Mapping) or not checkpoint.get("read_context"):
        return None
    result = _checkpoint_effect("goal.checkpoint_read_context.inspect_replay", {
        "runtime_root": str(runtime_root.resolve()),
        "goal_id": goal_id,
        "prior": dict(prior),
    })
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        raise RuntimeError("invalid typed checkpoint replay result")
    if not result["ok"]:
        raise CheckpointReadContextRejected(result)
    return dict(result)


def render_checkpoint_context(payload: Mapping[str, object]) -> str:
    # The decision basis is private local state, not a public/global projection.
    return "# LoopX Checkpoint Context\n\n```json\n" + json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n```"
