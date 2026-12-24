"""Recoverable Markdown delivery for provider-owned Todo state.

The canonical authority journal is the transaction-bound projection outbox:
each committed mutation already retains the complete canonical head and its
provider revision.  This adapter drains that durable intent into the legacy
Markdown compatibility view.  Delivery failure never rolls back or obscures
the canonical commit; a later mutation or explicit projection can replay the
current head idempotently.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
import importlib
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "exclusive_cross_runtime_file_lock": ("...file_lock", "exclusive_cross_runtime_file_lock"),
    "load_registry": ("...history", "load_registry"),
    "resolve_goal_state": ("..goals.state_resolution", "resolve_goal_state"),
    "LocalCoordinationAuthorityUnavailable": (
        "..coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "read_canonical_todos_if_promoted": ("..coordination.local_authority", "read_canonical_todos_if_promoted"),
    "local_authority_is_promoted": ("..coordination.local_authority", "local_authority_is_promoted"),
    "effect_runtime_request_scope": ("..effect_runtime", "effect_runtime_request_scope"),
    "TodoSectionProjectionError": (".machine_section_projection", "TodoSectionProjectionError"),
    "render_canonical_todo_sections": (".machine_section_projection", "render_canonical_todo_sections"),
    "load_completion_validation_declarations": (
        ".completion_validation_store",
        "load_completion_validation_declarations",
    ),
    "atomic_write_state_text": ("..runtime.document_io", "atomic_write_state_text"),
    "verify_state_text_durable": ("..runtime.document_io", "verify_state_text_durable"),
    "recovered_todo_projection_skeleton": (".projection_document", "recovered_todo_projection_skeleton"),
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


TODO_PROJECTION_DELIVERY_SCHEMA = "loopx_todo_projection_delivery_v0"


class ProjectionDeliveryStatus(StrEnum):
    """Stable cross-language states for canonical Todo display delivery."""
    PENDING = "pending"
    DELIVERED = "delivered"
    CURRENT = "current"
    NOT_REQUIRED = "not_required"


def parse_projection_delivery(value: object) -> ProjectionDeliveryStatus:
    if not isinstance(value, str):
        raise ValueError(f"unsupported projection_delivery: {value!r}")
    try:
        return ProjectionDeliveryStatus(value)
    except ValueError as error:
        raise ValueError(f"unsupported projection_delivery: {value!r}") from error


def projection_delivery_requires_ack(value: object) -> bool:
    return parse_projection_delivery(value) in {
        ProjectionDeliveryStatus.DELIVERED,
        ProjectionDeliveryStatus.CURRENT,
    }


def projection_delivery_for_mutation(changed: bool) -> ProjectionDeliveryStatus:
    """Map a committed mutation to its display outbox state."""
    return (
        ProjectionDeliveryStatus.PENDING
        if changed
        else ProjectionDeliveryStatus.NOT_REQUIRED
    )


def _read_text_exact(path: Path) -> str:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def project_current_canonical_todos(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    expected_provider_revision: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    execute: bool = True,
    registry_data: Mapping[str, object] | None = None,
    canonical_snapshot: Mapping[str, object] | None = None,
    expected_store_identity: str | None = None,
) -> dict[str, object]:
    """Render one exact canonical head into machine-owned Markdown regions."""
    with _resolve("effect_runtime_request_scope")():
        return _project_current_canonical_todos_impl(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            expected_provider_revision=expected_provider_revision,
            project=project,
            state_file=state_file,
            execute=execute,
            registry_data=registry_data,
            canonical_snapshot=canonical_snapshot,
            expected_store_identity=expected_store_identity,
        )


def _project_current_canonical_todos_impl(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    expected_provider_revision: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    execute: bool = True,
    registry_data: Mapping[str, object] | None = None,
    canonical_snapshot: Mapping[str, object] | None = None,
    expected_store_identity: str | None = None,
) -> dict[str, object]:
    """Render one exact canonical head into machine-owned Markdown regions."""

    registry = dict(registry_data) if registry_data is not None else _resolve("load_registry")(registry_path)
    goal, resolved_project, state_path = _resolve("resolve_goal_state")(
        registry=registry,
        goal_id=goal_id,
        project_override=project,
        state_file_override=state_file,
    )
    if goal is None:
        raise ValueError(f"goal {goal_id!r} is not present in the registry")
    read_promoted = _resolve("read_canonical_todos_if_promoted")
    with _resolve("exclusive_cross_runtime_file_lock")(
        state_path, operation="project_canonical_todo_sections"
    ):
        # The refresh planner can supply its complete authoritative snapshot.
        # It may age while refresh commits: durable confirmation below must still
        # observe the provider and can never be replaced by this earlier read.
        authority_read = (
            dict(canonical_snapshot)
            if canonical_snapshot is not None
            else read_promoted(
                runtime_root=runtime_root,
                goal_id=goal_id,
            )
        )
        if not isinstance(authority_read, dict):
            raise ValueError(
                "Todo Markdown projection requires promoted canonical authority"
            )
        recovered_missing = False
        changed = False
        confirmation: dict[str, object] | None = None
        attempt = 0
        while True:
            attempt += 1
            if (
                expected_store_identity is not None
                and authority_read.get("store_identity") != expected_store_identity
            ):
                raise ValueError("canonical Todo projection store identity changed")
            provider_revision = authority_read.get("provider_revision")
            if not isinstance(provider_revision, str) or not provider_revision:
                raise ValueError("canonical Todo authority omitted provider revision")
            if (
                expected_provider_revision is not None
                and provider_revision != expected_provider_revision
            ):
                raise ValueError(
                    "Todo Markdown projection provider revision does not match the "
                    "canonical read head"
                )
            missing_this_attempt = False
            try:
                source = _read_text_exact(state_path)
            except FileNotFoundError:
                recovered_missing = True
                missing_this_attempt = True
                source = _resolve("recovered_todo_projection_skeleton")(goal_id)
            todos_raw = authority_read.get("todos")
            todos_list = list(todos_raw) if isinstance(todos_raw, list) else []
            projection = _resolve("render_canonical_todo_sections")(
                source,
                todos_list,
                provider_revision=provider_revision,
                private_validation_declarations=_resolve("load_completion_validation_declarations")(
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    todos=todos_list,
                ),
                bounded_active_view=(
                    authority_read.get("source_authority") == "sqlite_v0"
                ),
                goal_id=goal_id,
            )
            if execute and projection.changed:
                # The projection is a primary-state write: it must respect the
                # same source-ownership and shadow-management fences as every
                # other Markdown writer, checked under the state lock it holds.
                from ..coordination.legacy_writer_fence import (
                    require_registry_source_write_allowed,
                )

                require_registry_source_write_allowed(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    state_file=state_path,
                )
                if missing_this_attempt:
                    _resolve("atomic_write_state_text")(state_path, projection.markdown, create_only=True)
                else:
                    _resolve("atomic_write_state_text")(state_path, projection.markdown)
                if _read_text_exact(state_path) != projection.markdown:
                    raise RuntimeError("Todo Markdown projection readback mismatch")
            elif execute:
                _resolve("verify_state_text_durable")(state_path, projection.markdown)
            changed = changed or projection.changed
            if not execute:
                break
            confirmed = read_promoted(
                omit_confirmed_todos=True,
                runtime_root=runtime_root, goal_id=goal_id,
                projection_readback={
                    "provider_revision": provider_revision,
                    "changed": changed,
                    "attempt": attempt,
                    "target": "pinned" if expected_provider_revision is not None else "latest",
                },
            )
            raw_readback = confirmed.get("projection_readback") if isinstance(confirmed, Mapping) else None
            if not isinstance(raw_readback, Mapping):
                raise ValueError("canonical projection confirmation is missing")
            if (
                expected_store_identity is not None
                and isinstance(confirmed, Mapping)
                and confirmed.get("store_identity") != expected_store_identity
            ):
                raise ValueError("canonical Todo projection store identity changed during readback")
            confirmation = dict(raw_readback)
            if confirmation.get("next_action") == "finish":
                break
            # TS owns the retry bound and exact-revision intent. Reuse the
            # complete confirmation snapshot instead of issuing another read.
            authority_read = dict(confirmed)

    return {
        "schema_version": TODO_PROJECTION_DELIVERY_SCHEMA,
        **(confirmation if confirmation is not None else {"status": "planned"}),
        "delivery_attempts": attempt,
        "source": "committed_authority_journal",
        "goal_id": goal_id,
        "state_file": str(state_path),
        "project": str(resolved_project) if resolved_project else None,
        "source_authority": authority_read.get("source_authority"),
        "provider_revision": projection.provider_revision,
        "todo_count": projection.todo_count,
        "changed": changed,
        "executed": execute,
        "source_sha256": projection.source_sha256,
        "rendered_sha256": projection.rendered_sha256,
        "narrative_sha256": projection.narrative_sha256,
        "section_record_sha256": projection.section_record_sha256,
        "active_fields_omitted": projection.active_fields_omitted,
        "omitted_active_records": list(projection.omitted_active_records),
        "parse_render_parity": True,
        "narrative_preserved": not recovered_missing,
        **({"recovery_scope": "todo_sections_only"} if recovered_missing else {}),
        "legacy_fallback_used": False,
    }


def settle_canonical_todo_projection(
    payload: dict[str, object],
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    project: Path | None = None,
    state_file: Path | None = None,
    only_if_promoted: bool = False,
    canonical_snapshot: Mapping[str, object] | None = None,
    registry_data: Mapping[str, object] | None = None,
    expected_store_identity: str | None = None,
) -> dict[str, object]:
    """Drain the committed provider head, preserving a successful mutation."""

    if payload.get("dry_run") is True or payload.get("status") == "planned":
        payload["projection_delivery"] = projection_delivery_for_mutation(False).value
        payload["projection_outbox"] = {
            "schema_version": TODO_PROJECTION_DELIVERY_SCHEMA,
            "status": ProjectionDeliveryStatus.NOT_REQUIRED.value,
            "source": "committed_authority_journal",
        }
        return payload
    trigger_revision = payload.get("provider_revision")
    trigger_cursor = payload.get("cursor")
    with _resolve("effect_runtime_request_scope")():
        try:
            if only_if_promoted and not _resolve("local_authority_is_promoted")(runtime_root=runtime_root, goal_id=goal_id):
                return payload
            if registry_data is not None:
                delivery = project_current_canonical_todos(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    project=project,
                    state_file=state_file,
                    execute=True,
                    registry_data=registry_data,
                    canonical_snapshot=canonical_snapshot,
                    expected_store_identity=expected_store_identity,
                )
            else:
                delivery = project_current_canonical_todos(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    project=project,
                    state_file=state_file,
                    execute=True,
                    canonical_snapshot=canonical_snapshot,
                    expected_store_identity=expected_store_identity,
                )
        except Exception as error:  # noqa: BLE001 - canonical commit already landed
            if isinstance(error, _resolve("LocalCoordinationAuthorityUnavailable")):
                reason_code = "todo_projection_authority_unavailable"
            elif isinstance(error, _resolve("TodoSectionProjectionError")):
                reason_code = "todo_projection_render_rejected"
            elif isinstance(error, OSError):
                reason_code = "todo_projection_write_unavailable"
            else:
                reason_code = "todo_projection_target_unavailable"
            delivery = {
                "schema_version": TODO_PROJECTION_DELIVERY_SCHEMA,
                "status": "pending",
                "source": "committed_authority_journal",
                "reason_code": reason_code,
                "error_class": error.__class__.__name__,
                "retryable": True,
                "recommended_action": (
                    "Repair the display or provider error, read the current provider revision "
                    "with todo list, then retry todo project-markdown for that revision."
                ),
                "retry_business_mutation": False,
            }
    if isinstance(trigger_revision, str) and trigger_revision:
        delivery["trigger_provider_revision"] = trigger_revision
    if isinstance(trigger_cursor, str) and trigger_cursor:
        delivery["trigger_cursor"] = trigger_cursor
    payload["projection_delivery"] = parse_projection_delivery(delivery["status"]).value
    payload["projection_outbox"] = delivery
    return payload


def recover_refresh_todo_projection(
    payload: dict[str, object],
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    project: Path | None = None,
    state_file: Path | None = None,
    canonical_snapshot: Mapping[str, object] | None = None,
    registry_data: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """A committed refresh/replay is a recovery opportunity, never a new Todo write.

    Keep legacy, rejected and preview calls unchanged. The journal already owns
    durable projection intent; there is no additional queue, receipt or quota
    event here. A display failure stays pending alongside the committed refresh.
    """
    if payload.get("dry_run") is True or not (
        payload.get("ok") is True or payload.get("appended") is True
    ):
        return payload
    return settle_canonical_todo_projection(
        payload,
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        project=project,
        state_file=state_file,
        only_if_promoted=True,
        canonical_snapshot=canonical_snapshot,
        registry_data=registry_data,
    )


__all__ = [
    "TODO_PROJECTION_DELIVERY_SCHEMA",
    "ProjectionDeliveryStatus",
    "parse_projection_delivery",
    "projection_delivery_requires_ack",
    "projection_delivery_for_mutation",
    "project_current_canonical_todos",
    "settle_canonical_todo_projection",
    "recover_refresh_todo_projection",
]
