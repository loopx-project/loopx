"""Provider-first Todo create bridge for a promoted local authority."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from uuid import uuid4
import hashlib
import importlib
import re

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_from_registry": ("...agent_registry", "registered_agent_ids_from_registry"),
    "authority_registry_source": ("..coordination.authority_source_capture", "authority_registry_source"),
    "LOCAL_AUTHORITY_SOURCES": ("..coordination.local_authority", "LOCAL_AUTHORITY_SOURCES"),
    "LocalCoordinationAuthorityUnavailable": (
        "..coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "raise_canonical_write_failure": ("..coordination.local_authority", "raise_canonical_write_failure"),
    "read_canonical_todos_if_promoted": ("..coordination.local_authority", "read_canonical_todos_if_promoted"),
    "CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS": (
        "..effect_runtime",
        "CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS",
    ),
    "EffectRuntimeResponseAmbiguous": ("..effect_runtime", "EffectRuntimeResponseAmbiguous"),
    "effect_runtime_result": ("..effect_runtime", "effect_runtime_result"),
    "now_local_iso": ("..runtime.time", "now_local_iso"),
    "normalize_todo_metadata_for_write": (".contract", "normalize_todo_metadata_for_write"),
    "normalize_todo_task_class": (".contract", "normalize_todo_task_class"),
    "todo_done_for_status": (".contract", "todo_done_for_status"),
    "completion_validation_declaration": (
        ".completion_validation_projection",
        "completion_validation_declaration",
    ),
    "completion_validation_declaration_sha256": (
        ".completion_validation_projection",
        "completion_validation_declaration_sha256",
    ),
    "project_completion_validation_authority": (
        ".completion_validation_projection",
        "project_completion_validation_authority",
    ),
    "persist_completion_validation_declaration": (
        ".completion_validation_store",
        "persist_completion_validation_declaration",
    ),
    "prepare_completion_validation_declaration": (
        ".completion_validation_store",
        "prepare_completion_validation_declaration",
    ),
    "read_completion_validation_declaration": (
        ".completion_validation_store",
        "read_completion_validation_declaration",
    ),
    "settle_canonical_todo_projection": (".provider_projection", "settle_canonical_todo_projection"),
}


def _resolve(name: str) -> Any:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def now_local() -> str:
    return _resolve("now_local_iso")(timespec="microseconds")


def create_canonical_todo_if_promoted(
    *, registry_path: Path, runtime_root: Path, goal_id: str, role: str,
    text: str, status: str, actor_agent_id: str | None,
    claimed_by: str | None, metadata: dict[str, Any], dry_run: bool,
    project: Path | None = None, state_file: Path | None = None,
    operation_id: str | None = None,
    expected_provider_revision: str | None = None,
    expected_registry_sha256: str | None = None,
    routing_registry_witness: dict[str, str] | None = None,
    expected_store_identity: str | None = None,
) -> dict[str, Any]:
    # The native writer guard selects the route under the same maintenance
    # lock as provider open and commit. A separate source read grants nothing.
    if operation_id is not None and not re.fullmatch(r"[A-Za-z0-9_.:-]+", operation_id):
        raise ValueError("operation_id must be a non-empty public-safe token")
    if expected_registry_sha256 is not None and expected_provider_revision is None:
        raise ValueError("A reviewed Todo create requires a canonical provider revision and registry digest")
    if expected_store_identity is not None and expected_registry_sha256 is None:
        raise ValueError("A reviewed Todo store requires a registry digest")
    operation_id = operation_id if operation_id is not None else f"todo-create:{uuid4().hex}"
    # Identity is independent of current Todo count: exact retries still address
    # the original operation after other creates, edits, completion or archive.
    todo_id = "todo_" + hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]
    normalized_metadata = _resolve("normalize_todo_metadata_for_write")(metadata)
    validation_source = {
        **normalized_metadata,
        **{
            field: metadata[field]
            for field in (
                "validation_command",
                "validation_command_argv",
                "validation_label",
                "validation_timeout_seconds",
            )
            if field in metadata
        },
    }
    validation_declaration = _resolve("completion_validation_declaration")(validation_source)
    provider_metadata = _resolve("project_completion_validation_authority")(validation_source)
    # TS owns the commit timestamp; transport retries must not change intent.
    provider_metadata.pop("updated_at", None)
    todo = {
        "schema_version": "todo_domain_record_v0",
        "todo_id": todo_id,
        "role": role,
        "status": status,
        "done": _resolve("todo_done_for_status")(status),
        "text": text,
        "archive_state": "active",
        "task_class": _resolve("normalize_todo_task_class")(
            provider_metadata.get("task_class"), text=text,
            action_kind=provider_metadata.get("action_kind"),
        ),
        **provider_metadata,
        **{key: metadata[key] for key in ("priority", "title") if key in metadata and metadata.get("priority") is not None},
        **({"claimed_by": claimed_by} if claimed_by else {}),
    }
    with _resolve("authority_registry_source")(registry_path, routing_registry_witness=routing_registry_witness) as registry_source:
        registered = _resolve("registered_agent_ids_from_registry")(registry_path, goal_id)
    if validation_declaration is not None and not dry_run:
        _resolve("prepare_completion_validation_declaration")(runtime_root=runtime_root,
            goal_id=goal_id, declaration=validation_declaration)
    authority_unavailable = _resolve("LocalCoordinationAuthorityUnavailable")
    try:
        result = _resolve("effect_runtime_result")(
            "coordination.local_authority.todo_create",
            {
                "schema_version": (
                    "loopx_local_coordination_todo_create_request_v3" if expected_registry_sha256 is not None
                    else "loopx_local_coordination_todo_create_request_v2" if expected_provider_revision is not None
                    else "loopx_local_coordination_todo_create_request_v1"
                ),
                **({"expected_provider_revision": expected_provider_revision}
                    if expected_provider_revision is not None else {}),
                **({"expected_registry_sha256": expected_registry_sha256}
                   if expected_registry_sha256 is not None else {}),
                **({"expected_store_identity": expected_store_identity}
                    if expected_store_identity is not None else {}),
                "runtime_root": str(runtime_root.resolve()),
                "goal_id": goal_id,
                "todo": todo,
                "actor_agent_id": actor_agent_id,
                "registered_agents": registered,
                "registry_source": registry_source,
                "operation_id": operation_id,
                "dry_run": dry_run,
                "observed_at": now_local(),
            },
            timeout=_resolve("CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS"),
        )
    except _resolve("EffectRuntimeResponseAmbiguous") as error:
        raise authority_unavailable(
            "Todo create may have committed; inspect todo receipt with this operation id, "
            "then retry the same todo add intent with --operation-id",
            code="todo_create_response_ambiguous",
            payload={"goal_id": goal_id, "operation_id": operation_id,
                     "recovery": {"operation_id": operation_id, "retry_with_same_operation_id": True}},
        ) from error
    authority_sources = _resolve("LOCAL_AUTHORITY_SOURCES")
    if not isinstance(result, dict) or result.get("status") not in {
        "applied", "recovered", "replayed", "no_change", "planned",
    } or result.get("source_authority") not in authority_sources or (
        result.get("decision_read_from_provider") is not True
        or result.get("legacy_fallback_used") is not False
    ):
        payload = result if isinstance(result, dict) else {}
        _resolve("raise_canonical_write_failure")(
            payload,
            goal_id=goal_id,
            operation="todo_create",
        )
        if (
            payload.get("status") == "missing"
            and payload.get("source_authority") in authority_sources
            and payload.get("decision_read_from_provider") is True
            and payload.get("legacy_fallback_used") is False
        ):
            unavailable_payload = dict(payload)
            unavailable_payload["recovery"] = {
                "action": "restore_canonical_authority",
                "runtime_root": str(runtime_root.expanduser().resolve(strict=False)),
                "goal_id": goal_id,
                "legacy_markdown_fallback_allowed": False,
                "retry_after": "canonical_provider_readback_loaded",
            }
            raise authority_unavailable(
                "canonical Todo authority is unavailable",
                code="local_authority_todo_list_unavailable",
                payload=unavailable_payload,
            )
        raise authority_unavailable(
            str(payload.get("reason") or "canonical Todo create failed; reread before retry"),
            code=str(payload.get("reason_code") or payload.get("conflict_kind")
                     or "todo_create_failed"), payload={**payload, "operation_id": operation_id},
        )
    canonical_todo_id = str(result.get("todo_id") or "")
    canonical_todo = result.get("todo")
    if validation_declaration is not None and not dry_run:
        expected_digest = _resolve("completion_validation_declaration_sha256")(
            validation_declaration
        )
        if (
            not canonical_todo_id
            or not isinstance(canonical_todo, dict)
            or canonical_todo.get("todo_id") != canonical_todo_id
            or canonical_todo.get("completion_validation_required") is not True
            or canonical_todo.get("completion_validation_sha256") != expected_digest
        ):
            raise authority_unavailable(
                "accepted canonical Todo does not match its private validation declaration",
                code="todo_create_validation_publication_mismatch",
                payload={
                    "source_authority": result.get("source_authority"),
                    "goal_id": goal_id,
                    "todo_id": canonical_todo_id or None,
                    "provider_status": result.get("status"),
                },
            )
        # A replay describes the original create, not the current validator.
        # Never deliberately regress the compatibility alias after a revision.
        current_todo = canonical_todo
        if result.get("status") in {"recovered", "replayed"}:
            current = _resolve("read_canonical_todos_if_promoted")(runtime_root=runtime_root, goal_id=goal_id)
            current_todo = next((item for item in (current or {}).get("todos", [])
                                 if item.get("todo_id") == canonical_todo_id), {})
        if current_todo.get("completion_validation_sha256") == expected_digest:
            _resolve("persist_completion_validation_declaration")(
                runtime_root=runtime_root, goal_id=goal_id, todo_id=canonical_todo_id,
                declaration=validation_declaration,
            )
        if _resolve("read_completion_validation_declaration")(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=canonical_todo_id,
            expected_digest=expected_digest,
        ) != validation_declaration:
            raise authority_unavailable(
                "accepted Todo validation declaration failed private-store readback",
                code="todo_create_validation_publication_readback_mismatch",
                payload={
                    "source_authority": result.get("source_authority"),
                    "goal_id": goal_id,
                    "todo_id": canonical_todo_id,
                    "provider_status": result.get("status"),
                },
            )
    settled = _resolve("settle_canonical_todo_projection")({
        "ok": True,
        "operation_id": operation_id,
        "goal_id": goal_id,
        "role": role,
        "todo_id": canonical_todo_id or todo_id,
        "todo": text,
        "dry_run": dry_run,
        "added": result.get("changed") is True,
        "already_exists": result.get("changed") is not True,
        **result,
    }, registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
        project=project, state_file=state_file)
    return cast(dict[str, Any], settled)
