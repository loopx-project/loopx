"""Registered-source adapters for the typed interaction context owner.

Read source bodies, not summaries or displayed commands. Selection, fulfillment
and dependent-work policy remain in TypeScript; this module grants no effects.
"""
from __future__ import annotations

from hashlib import sha256
import importlib
from pathlib import Path
from typing import Any

from .work_item_regular_file_io import read_regular_file_bytes

_MAX_GOAL_STATE_BYTES = 16 * 1024 * 1024

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("...history", "load_registry"),
    "DEFAULT_REQUEST_TIMEOUT_SECONDS": ("..effect_runtime", "DEFAULT_REQUEST_TIMEOUT_SECONDS"),
    "effect_runtime_request_scope": ("..effect_runtime", "effect_runtime_request_scope"),
    "effect_runtime_result": ("..effect_runtime", "effect_runtime_result"),
    "LOCAL_COORDINATION_TODO_LIST_TIMEOUT_SECONDS": (
        "..coordination.local_authority",
        "LOCAL_COORDINATION_TODO_LIST_TIMEOUT_SECONDS",
    ),
    "inspect_goal_acceptance": ("..goals.acceptance", "inspect_goal_acceptance"),
    "resolve_goal_state": ("..goals.state_resolution", "resolve_goal_state"),
    "EffectiveAction": ("..quota.effective_action", "EffectiveAction"),
    "list_goal_todos": ("..todos.list_readback", "list_goal_todos"),
    "find_todo_regions": ("..todos.machine_region", "find_todo_regions"),
    "visible_markdown_lines": ("..todos.machine_region", "visible_markdown_lines"),
    "is_sqlite_archive_summary_pointer": (
        "..todos.machine_section_projection",
        "is_sqlite_archive_summary_pointer",
    ),
    "is_monitor_receipt_line": ("..scheduler.monitor_batch_receipts", "is_monitor_receipt_line"),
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


def _source_content(
    read: dict[str, Any], *, registry_path: Path, runtime_root: Path, goal_id: str,
    todo_id: str | None, agent_id: str | None = None, inline_goal_source: bool = False,
) -> dict[str, Any]:
    source = read.get("source")
    if source == "goal_state":
        _goal, _project, state_file = _resolve("resolve_goal_state")(
            registry=_resolve("load_registry")(registry_path), goal_id=goal_id,
            project_override=None, state_file_override=None)
        source_bytes = read_regular_file_bytes(
            state_file.expanduser().resolve(),
            max_bytes=_MAX_GOAL_STATE_BYTES,
            label="goal state file",
            allow_hard_links=True,
        )
        text = source_bytes.decode("utf-8")
        content: dict[str, Any] = {"state_file": str(state_file),
            "revision": "sha256:" + sha256(source_bytes).hexdigest()}
        # Only marked sources can exclude generated blocks and lines that
        # match the archive or Monitor codec. Unmarked or mixed sources still
        # require the original full read.
        lines = text.splitlines(keepends=True)
        visible = _resolve("visible_markdown_lines")(lines)
        regions = _resolve("find_todo_regions")(lines, visible=visible)
        if regions and all(region.marked for region in regions):
            todo_ranges = [(region.start + 1, region.end, region.role) for region in regions]
            skipped = {index for region in regions for index in range(region.start, region.end)}
            archive_ranges: list[list[int]] = []
            receipt_ranges: list[list[int]] = []
            is_archive_pointer = _resolve("is_sqlite_archive_summary_pointer")
            is_monitor_receipt = _resolve("is_monitor_receipt_line")
            for index in sorted(visible - skipped):
                if is_archive_pointer(lines[index], goal_id=goal_id):
                    ranges = archive_ranges
                elif is_monitor_receipt(lines[index], goal_id=goal_id):
                    ranges = receipt_ranges
                else:
                    continue
                line = index + 1
                if ranges and ranges[-1][1] == line - 1:
                    ranges[-1][1] = line
                else:
                    ranges.append([line, line])
                skipped.add(index)
            todo_ranges.extend((start, end, "archive") for start, end in archive_ranges)
            content.update(text="".join(line for index, line in enumerate(lines) if index not in skipped),
                excluded_todo_regions=[{
                    "role": role, "start_line": start, "end_line": end,
                    "revision": "sha256:" + sha256(
                        "".join(lines[start - 1:end]).encode("utf-8")).hexdigest(),
                } for start, end, role in sorted(todo_ranges)])
            if receipt_ranges:
                # The complete source revision already binds every byte and
                # interval. Repeating a separate hash for each historical line
                # grows the current prompt without adding recovery information.
                content["excluded_monitor_receipts"] = {
                    "count": sum(end - start + 1 for start, end in receipt_ranges),
                    "line_ranges": receipt_ranges,
                }
        if inline_goal_source and "text" not in content:
            content.update(text=text, full_source=True)
        return content
    if source == "goal_acceptance":
        # The typed acceptance owner scopes task-binding observations while
        # retaining the complete Goal contract and cumulative outcomes. The
        # selected-Todo read owns its body; do not transport it a second time
        # through the bounded acceptance RPC before discarding it here.
        return _resolve("inspect_goal_acceptance")(registry_path=registry_path, goal_id=goal_id,
            runtime_root=str(runtime_root), todo_id=todo_id, context_agent_id=agent_id, include_work_details=False)
    raise ValueError("unregistered work context source")


def _user_context(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
) -> dict[str, Any]:
    # Reuse the canonical scope owner (global/blocks_agent/bound_agent and
    # legacy scoping). The typed owner restores full text after scope filtering
    # from this same canonical snapshot, not a separate read for each body.
    inventory = _resolve("list_goal_todos")(registry_path=registry_path, goal_id=goal_id,
        role="user", status="open", agent_id=agent_id,
        runtime_root_arg=str(runtime_root), full_text=True)
    return {"source": inventory["source"], "authority_read": inventory.get("authority_read"),
        "todos": inventory["todos"]}


def _reuse_review_yardstick_corrections(
    payload: dict[str, Any], work_graph: dict[str, Any], todo_id: str,
) -> None:
    # The same finding can also appear in an expanded work-source read.
    # Carry the typed review's correction to that copy without reading history again.
    review = (payload.get("autonomous_replan_obligation") or {}).get("replan_context") or {}
    basis = review.get("explore_basis") or {}
    cues = work_graph.get("work_yardsticks")
    if not isinstance(cues, list) or basis.get("availability") != "available":
        return
    keys = ("todo_id", "source_finding_id", "node_id")
    optional_scope = ("acceptance_ref", "authoritative")
    for correction in basis.get("work_yardsticks") or []:
        rejected = correction.get("rejected_candidate") if isinstance(correction, dict) else None
        candidate = rejected.get("candidate_ref") if isinstance(rejected, dict) else None
        if not isinstance(candidate, str) or correction.get("todo_id") != todo_id:
            continue
        keeps_leader = "comparison_candidate_ref" in correction
        original_candidates = (correction["comparison_candidate_ref"],) if keeps_leader else (candidate, None)
        removed = {"cue"} if keeps_leader else {"comparison_candidate_ref", "cue"}
        for index, cue in enumerate(cues):
            if (isinstance(cue, dict) and cue.get("comparison_candidate_ref") in original_candidates
                    and all(cue.get(key) == correction.get(key) for key in keys)
                    and all(key not in cue or cue[key] == correction.get(key) for key in optional_scope)):
                cues[index] = {key: value for key, value in cue.items() if key not in removed}
                cues[index].update(rejected_candidate=rejected, comparison_cue=correction["comparison_cue"])
                if "next_probe_candidate" in correction:
                    cues[index]["next_probe_candidate"] = correction["next_probe_candidate"]


def _attach_stride_meta_goal_context(
    payload: dict[str, Any], *, runtime_root: Path,
) -> None:
    review = payload.get("effective_action") == _resolve("EffectiveAction").AUTONOMOUS_REPLAN_REQUIRED
    if not payload.get("should_run") or not (review or payload.get("normal_delivery_allowed")):
        return
    selected = payload.get("selected_todo")
    agent = (payload.get("agent_identity") or {}).get("agent_id")
    goal_id = payload.get("goal_id")
    channel = (payload.get("interaction_contract") or {}).get("agent_channel") or {}
    context = channel.get("work_context")
    if not agent or not goal_id or not isinstance(context, dict) or not isinstance(selected, dict):
        return
    todo_id = selected.get("todo_id")
    if not isinstance(todo_id, str):
        return
    work_graph = None
    for source_index, source in enumerate(context.get("sources") or []):
        if (not isinstance(source, dict) or source.get("kind") != "explore_turn_context"
                or source.get("capability_id") != "explore"):
            continue
        view = source.get("content")
        if (isinstance(view, dict) and view.get("ok") is True and view.get("graph_enabled") is True
                and view.get("goal_id") == goal_id and view.get("agent_id") == agent
                and view.get("todo_id") in (None, todo_id) and isinstance(view.get("graph"), dict)):
            work_graph = view["graph"]
            break
    if review:
        if work_graph is not None:
            _reuse_review_yardstick_corrections(payload, work_graph, todo_id)
        return

    from .replan_context_codec import read_todo_stride_meta_goal

    # Forward only the existing Explore cue projection. The typed owner
    # matches it to the same question before looking up a settled proof.
    yardstick_sources = []
    sources = context.get("sources")
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict) or source.get("kind") != "explore_turn_context":
            continue
        view = source.get("content")
        graph = view.get("graph") if isinstance(view, dict) else None
        if not isinstance(graph, dict) or "work_yardstick_capture" not in graph:
            continue
        yardstick_sources.append({
            "kind": source["kind"], "capability_id": source.get("capability_id"),
            "content": {
                **{key: view[key] for key in ("ok", "graph_enabled", "goal_id", "agent_id", "todo_id") if key in view},
                "graph": {key: graph[key] for key in ("work_yardstick_capture", "work_yardsticks") if key in graph},
            },
        })
    try:
        record = read_todo_stride_meta_goal(runtime_root=runtime_root, goal_id=goal_id,
            todo_id=todo_id, agent_id=agent, goal_ref=payload.get("goal_ref"), include_evidence="latest_verification",
            work_graph=work_graph, yardstick_sources=yardstick_sources)
    except (ValueError, OSError, RuntimeError):
        context["stride_meta_goal"] = {"unavailable": True}
        return
    if record is not None and not record["meta_goal"].get("resolution"):
        context["stride_meta_goal"] = record
        cues = work_graph.get("work_yardsticks") if work_graph is not None else None
        for cue_index, cue in enumerate(cues if isinstance(cues, list) else []):
            if (isinstance(cue, dict) and cue.get("todo_id") == todo_id
                    and isinstance(cue.get("next_probe_candidate"), dict)
                    and isinstance(cue.get("comparison_cue"), str)):
                # Keep the exact probe with the selected capture. The initial
                # reader presents its instruction beside the next choice.
                context["next_probe_instruction"] = {
                    "source_pointer": (
                        f"/interaction_contract/agent_channel/work_context/sources/{source_index}"
                        f"/content/graph/work_yardsticks/{cue_index}"
                    ),
                    "text": cue.pop("comparison_cue"),
                }
                break


def attach_work_context(payload: dict[str, Any], *, registry_path: Path,
                        runtime_root: Path, hook_dispatch: dict[str, Any] | None,
                        context_navigation: bool | None = None,
                        inline_goal_source: bool = False) -> None:
    with _resolve("effect_runtime_request_scope")():
        _attach_work_context_impl(
            payload,
            registry_path=registry_path,
            runtime_root=runtime_root,
            hook_dispatch=hook_dispatch,
            context_navigation=context_navigation,
            inline_goal_source=inline_goal_source,
        )


def _attach_work_context_impl(payload: dict[str, Any], *, registry_path: Path,
                              runtime_root: Path, hook_dispatch: dict[str, Any] | None,
                              context_navigation: bool | None = None,
                              inline_goal_source: bool = False) -> None:
    packet_selected = payload.get("selected_todo")
    selected_text_snapshot = None
    if isinstance(packet_selected, dict):
        selected_text_snapshot = packet_selected.pop("_context_text_sha256", None)
    interaction = payload.get("interaction_contract")
    if not isinstance(interaction, dict):
        return
    channel = interaction.get("agent_channel") or {}
    reads = channel.get("required_reads") or []
    goal_id = payload.get("goal_id")
    agent_id = (payload.get("agent_identity") or {}).get("agent_id")
    if not goal_id:
        return
    # The typed planner needs the selection inputs, not the admission body
    # that the public reader and final capture continue to own.
    cli = interaction.get("cli_channel")
    orchestration = payload.get("task_orchestration_contract")
    plan = _resolve("effect_runtime_result")("work_item.context.plan", {"packet": {
        "selected_todo": packet_selected,
        "effective_action": payload.get("effective_action"),
        "task_orchestration_contract": {
            key: orchestration.get(key) for key in ("schema_version", "mode", "primary_todo_id")
        } if isinstance(orchestration, dict) else {},
        "interaction_contract": {"cli_channel": {
            "selection_required": cli.get("selection_required"),
        } if isinstance(cli, dict) else {}},
    }})
    selected = plan.get("selected_todo")
    if isinstance(selected, dict) and isinstance(selected_text_snapshot, str):
        selected["_context_text_sha256"] = selected_text_snapshot
    results = [dict(item) for item in (hook_dispatch or {}).get("contexts", [])]
    todo_id = plan.get("todo_id")
    # Complete Turn callers inherit the shared navigation default. Quota
    # explicitly chooses its transport, even when it includes the full Goal.
    navigate = inline_goal_source if context_navigation is None else context_navigation
    acceptance_navigation = navigate and (
        todo_id is not None or payload.get("effective_action") == _resolve("EffectiveAction").AUTONOMOUS_REPLAN_REQUIRED
    )
    for read in reads:
        if read.get("source") not in {"goal_state", "goal_acceptance"}:
            continue
        result = {"command": read["command"]}
        try:
            result["content"] = _source_content(read, registry_path=registry_path,
                runtime_root=runtime_root, goal_id=goal_id, todo_id=todo_id,
                agent_id=agent_id if acceptance_navigation else None, inline_goal_source=inline_goal_source)
        except (OSError, ValueError, RuntimeError):
            result["error_code"] = "context_source_unavailable"
        results.append(result)
    users = None
    if agent_id and plan.get("read_user_todos"):
        try:
            users = _user_context(registry_path=registry_path, runtime_root=runtime_root,
                goal_id=goal_id, agent_id=agent_id)
        except (OSError, ValueError, RuntimeError):
            users = {"error_code": "context_source_unavailable"}
    project_request = {
        "required_reads": reads, "source_results": results,
        "selected_todo": plan.get("selected_todo"), "user_todos": users,
        "hook_dispatch": hook_dispatch,
        "source_context": {"runtime_root": str(runtime_root.expanduser().resolve(strict=False)), "goal_id": goal_id},
        **({"require_full_goal_source": True} if inline_goal_source else {}),
    }
    project_timeout = (
        _resolve("LOCAL_COORDINATION_TODO_LIST_TIMEOUT_SECONDS")
        if any(read.get("source") == "selected_todo" for read in reads)
        else _resolve("DEFAULT_REQUEST_TIMEOUT_SECONDS")
    )
    projected = _resolve("effect_runtime_result")(
        "work_item.context.project", project_request, large_local_snapshot=True, timeout=project_timeout,
    )
    if (
        not projected["work_context"]["complete"]
        and registry_path is not None
        and isinstance(plan.get("selected_todo"), dict)
        and any(
            isinstance(failure, dict) and failure.get("source") == "selected_todo"
            for failure in (projected["work_context"].get("failures") or [])
        )
    ):
        from ..turn_driver.replan_successor_publication import (
            projected_settled_unpublished_selected_todo_context_result,
        )

        projected_selected = projected_settled_unpublished_selected_todo_context_result(
            registry_path=registry_path,
            runtime_root=runtime_root.expanduser().resolve(strict=False),
            goal_id=goal_id,
            todo_id=str(plan["selected_todo"].get("todo_id") or ""),
        )
        if projected_selected is not None:
            reprojected_results = [
                *results,
                *[
                    {"command": read["command"], "content": projected_selected}
                    for read in reads
                    if read.get("source") == "selected_todo"
                ],
            ]
            reprojected_request = {k: v for k, v in project_request.items() if k != "source_context"}
            reprojected_request["source_results"] = reprojected_results
            projected = _resolve("effect_runtime_result")(
                "work_item.context.project",
                reprojected_request,
                large_local_snapshot=True,
                timeout=project_timeout,
            )
    # An older runtime must not silently ignore the requested delivery profile.
    profile = projected.pop("source_delivery_profile", None)
    if inline_goal_source and profile != "complete_goal_v1":
        raise RuntimeError("Complete Goal source delivery is unsupported by this runtime")
    channel.update(projected)
    _attach_stride_meta_goal_context(payload, runtime_root=runtime_root)
    selected_todo = payload.get("selected_todo")
    if isinstance(selected_todo, dict):
        selected_todo.pop("content_revision", None)
        selected_todo.pop("_context_text_sha256", None)
        selected_todo.pop("_context_text_display_only", None)
    work_context = channel.get("work_context")
    if isinstance(work_context, dict):
        sources = work_context.get("sources")
        for source in sources if isinstance(sources, list) else []:
            content = source.get("content") if isinstance(source, dict) else None
            todo = content.get("todo") if isinstance(content, dict) else None
            if isinstance(todo, dict):
                todo.pop("content_revision", None)
            graph = content.get("graph") if isinstance(content, dict) and source.get("kind") == "explore_turn_context" else None
            cues = graph.get("work_yardsticks") if isinstance(graph, dict) else None
            for cue in cues if isinstance(cues, list) else []:
                if isinstance(cue, dict):
                    cue.pop("candidate_labels", None)
                    cue.pop("labeled_comparison_points", None)
    if not projected["work_context"]["complete"]:
        channel["delivery_allowed"] = False
    # Bodies have one carrier. Historical pointers are not another instruction
    # to execute the same read; explicit diagnostics retain hook metadata only.
    payload.pop("required_reads", None)
    # The Goal path is needed while constructing the exact progressive read,
    # but is local routing metadata rather than public packet content.
    payload.pop("goal_state_file", None)
