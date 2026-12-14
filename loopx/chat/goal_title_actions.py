"""Bind a title-only edit to the reviewed project registry snapshot."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ..chat import redact_local_paths
from ..control_plane.collaboration.action_store import ChatActionStore
from ..control_plane.goals.configure_goal_service import (
    _locked_goal_projection,
    _resolve_authoritative_source_registry,
    resolve_configure_goal_sync_target,
)
from ..control_plane.projects.registry_codec import decode_registry_snapshot
from ..global_registry import sync_project_registry_to_global
from ..history import load_registry
from ..paths import global_registry_path
from ..registry import find_registry_goal


def _basis(source: Path, digest: str, goal: dict[str, Any], title: str) -> dict[str, str]:
    from .actions import _digest

    return {
        "goal_id": goal["id"],
        "source_identity": _digest(str(source)),
        "source_content_sha256": digest,
        "current_title": redact_local_paths(str(goal.get("display_name") or "")),
        "next_title": title,
    }


class ChatGoalTitleActionMixin:
    store: ChatActionStore
    registry_path: Path
    runtime_root_override: str | None

    def _goal_title_preview(self, parameters: dict[str, Any]) -> dict[str, str]:
        goal_id = parameters["goal_id"]
        source = _resolve_authoritative_source_registry(registry_path=self.registry_path, goal_id=goal_id)
        raw = source.read_bytes()
        goal = find_registry_goal(decode_registry_snapshot(source, raw), goal_id)
        if goal is None:
            raise ValueError("Goal was not found in the source registry")
        return _basis(source, hashlib.sha256(raw).hexdigest(), goal, parameters["title"])

    def _apply_goal_title(
        self, proposal_id: str, proposal: dict[str, Any], parameters: dict[str, Any],
    ) -> dict[str, Any]:
        from .actions import _digest, _receipt_id

        goal_id, title = parameters["goal_id"], parameters["title"]

        def finish(fingerprint: str, receipt: dict[str, Any]) -> dict[str, Any]:
            stored = self.store.apply(proposal_id, current_state_fingerprint=fingerprint, receipt=receipt)
            return {"proposal": stored, "turn": None}

        try:
            source = _resolve_authoritative_source_registry(registry_path=self.registry_path, goal_id=goal_id)
            # A shared Chat registry is itself the projection being edited.
            if source != self.registry_path:
                runtime = str(self.registry_path.parent)
            else:
                resolution = resolve_configure_goal_sync_target(
                    registry_path=source, goal_id=goal_id, runtime_root_override=self.runtime_root_override,
                )
                runtime = str(resolution["target_runtime_root"])
        except (ValueError, FileNotFoundError):
            return finish(_digest({"unavailable": goal_id}), {})

        target = global_registry_path(Path(runtime))
        with _locked_goal_projection(
            requested_registry=self.registry_path, source_registry=source, goal_id=goal_id,
            runtime_root_override=runtime, operation="rename_goal",
        ) as (transaction, _, current_source):
            payload = transaction.payload_copy()
            goal = find_registry_goal(payload, goal_id)
            if source != current_source or goal is None:
                return finish(_digest({"source": str(current_source), "missing": goal is None}), {})
            basis = _basis(source, transaction.source_read_witness()["sha256"], goal, title)
            fingerprint = _digest(basis)
            if fingerprint != proposal["expected_state_fingerprint"]:
                return finish(fingerprint, {})

            changed = goal.get("display_name") != title
            if source != target:
                projected = find_registry_goal(load_registry(target), goal_id) if target.exists() else None
                route = (projected or {}).get("source_registry")
                if route and Path(route).expanduser().resolve() != source:
                    return finish(_digest({"conflicting_source": route}), {})
            if changed:
                goal["display_name"] = title
                transaction.commit(payload)
            if source != target:
                sync = sync_project_registry_to_global(
                    registry_path=source, runtime_root_override=runtime, goal_id=goal_id,
                    _global_registry_lock_held=True,
                )
                if not sync["ok"]:
                    raise ValueError("Goal projection sync failed")
            for path in {source, target}:
                row = find_registry_goal(load_registry(path), goal_id)
                if row is None or row.get("display_name") != title:
                    raise ValueError("Goal title readback failed")
            return finish(fingerprint, {
                "receipt_id": _receipt_id([proposal_id, goal_id, title]),
                "outcome": "goal_renamed" if changed else "goal_title_unchanged",
                "projection_verified": True,
                "resource_ids": {"goal_id": goal_id, "title": title, "previous_title": basis["current_title"]},
            })
