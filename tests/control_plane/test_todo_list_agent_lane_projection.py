from __future__ import annotations

import json
from pathlib import Path

from loopx.control_plane.todos.contract import encode_metadata_value
from loopx.control_plane.todos.markdown import render_todo_markdown
from loopx.todos import list_goal_todos

GOAL_ID = "todo-list-agent-lane-goal"
AGENT_ID = "codex-quality-qualification"
OTHER_AGENT_ID = "codex-other-agent"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _todo_line(
    *,
    todo_id: str,
    text: str,
    status: str,
    task_class: str,
    metadata: str,
) -> list[str]:
    marker = " " if status in {"open", "blocked"} else "x"
    return [
        f"- [{marker}] {text}",
        (
            "  <!-- loopx:todo "
            f"todo_id={todo_id} status={status} task_class={task_class} "
            f"{metadata} -->"
        ),
    ]


def _write_fixture(tmp_path: Path, *, initialize: bool = True) -> tuple[Path, Path]:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state_relative = Path(".local/goals") / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file = project / state_relative
    state_file.parent.mkdir(parents=True)

    lines = [
        "---",
        "status: active",
        "updated_at: 2026-01-01T00:00:00+00:00",
        "---",
        "",
        "# Todo List Agent Lane Fixture",
        "",
        "## User Todo",
        "",
    ]
    lines.extend(
        _todo_line(
            todo_id="todo_user_done_000",
            text="Completed current-agent user action 0.",
            status="done",
            task_class="user_action",
            metadata=f"bound_agent={AGENT_ID}",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_user_current_action",
            text="Review the current agent result.",
            status="open",
            task_class="user_action",
            metadata=f"bound_agent={AGENT_ID} action_kind=review_current",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_user_other_action",
            text="Review another agent result.",
            status="open",
            task_class="user_action",
            metadata=f"bound_agent={OTHER_AGENT_ID} action_kind=review_other",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_user_current_gate",
            text="Approve the current agent decision.",
            status="open",
            task_class="user_gate",
            metadata=f"blocks_agent={AGENT_ID} action_kind=approve_current",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_user_other_gate",
            text="Approve another agent decision.",
            status="open",
            task_class="user_gate",
            metadata=f"blocks_agent={OTHER_AGENT_ID} action_kind=approve_other",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_user_legacy",
            text="Resolve one legacy unscoped user item.",
            status="open",
            task_class="user_action",
            metadata="action_kind=legacy_unscoped",
        )
    )
    for index in range(1, 50):
        lines.extend(
            _todo_line(
                todo_id=f"todo_user_done_{index:03d}",
                text=f"Completed current-agent user action {index}.",
                status="done",
                task_class="user_action",
                metadata=f"bound_agent={AGENT_ID}",
            )
        )

    lines.extend(["", "## Agent Todo", ""])
    lines.extend(
        _todo_line(
            todo_id="todo_agent_current",
            text="Execute the current agent advancement.",
            status="open",
            task_class="advancement_task",
            metadata=(
                f"claimed_by={AGENT_ID} action_kind=current_work "
                "note="
                + encode_metadata_value(
                    "phase A validated; resume from durable state"
                )
            ),
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_agent_unclaimed",
            text="Execute one unclaimed advancement.",
            status="open",
            task_class="advancement_task",
            metadata="action_kind=unclaimed_work",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_agent_other",
            text="Execute another agent advancement.",
            status="open",
            task_class="advancement_task",
            metadata=f"claimed_by={OTHER_AGENT_ID} action_kind=other_work",
        )
    )
    lines.extend(
        _todo_line(
            todo_id="todo_agent_deferred",
            text="Resume the current agent work when network capacity returns.",
            status="deferred",
            task_class="advancement_task",
            metadata=(f"claimed_by={AGENT_ID} resume_when=capacity_available:network"),
        )
    )
    long_done_text = "Completed historical detail " + ("that stays cold " * 20)
    for index in range(220):
        lines.extend(
            _todo_line(
                todo_id=f"todo_agent_done_{index:03d}",
                text=f"{long_done_text}{index}.",
                status="done",
                task_class="advancement_task",
                metadata=f"claimed_by={AGENT_ID} action_kind=historical_work",
            )
        )
    state_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    registry_path = project / ".loopx/registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_relative),
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": [AGENT_ID, OTHER_AGENT_ID],
                        },
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    from canonical_authority_fixture import initialize_canonical_source_fixture
    if initialize:
        initialize_canonical_source_fixture(runtime, GOAL_ID, state_path=state_file, provider="sqlite")
    return registry_path, state_file


def test_agent_lane_default_is_bounded_and_keeps_active_identity(
    tmp_path: Path,
) -> None:
    registry_path, _ = _write_fixture(tmp_path)

    payload = list_goal_todos(
        registry_path=registry_path,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
    )

    assert payload["todo_count"] == 276
    assert payload["returned_todo_count"] == 6
    assert payload["todo_list_projection"] == {
        "schema_version": "agent_lane_todo_list_projection_v0",
        "view": "agent_lane_hot_path",
        "matched_todo_count": 276,
        "returned_todo_count": 6,
        "item_limit_per_role": 12,
        "counts_cover_full_match": True,
        "full_detail_cold_paths": [
            "todo list with --role, --status, or --todo-id",
            "todo list without --agent-id",
            "active state",
        ],
    }
    assert {item["todo_id"] for item in payload["user_todos"]["items"]} == {
        "todo_user_current_action",
        "todo_user_current_gate",
        "todo_user_legacy",
    }
    assert {item["todo_id"] for item in payload["agent_todos"]["items"]} == {
        "todo_agent_current",
        "todo_agent_unclaimed",
        "todo_agent_deferred",
    }
    current = next(
        item
        for item in payload["agent_todos"]["items"]
        if item["todo_id"] == "todo_agent_current"
    )
    assert current["note"] == "phase A validated; resume from durable state"
    assert payload["user_todos"]["done_count"] == 50
    assert payload["agent_todos"]["done_count"] == 221
    assert all(item["status"] != "done" for item in payload["todos"])
    assert len(json.dumps(payload, ensure_ascii=False, indent=2)) < 30_000
    assert len(render_todo_markdown(payload)) < 8_500


def test_agent_lane_retains_bounded_blocked_advancement_reason(
    tmp_path: Path,
) -> None:
    registry_path, state_file = _write_fixture(tmp_path)
    blocked = _todo_line(
        todo_id="todo_agent_blocked",
        text="[P0] Resume the blocked deliverable.",
        status="blocked",
        task_class="advancement_task",
        metadata=(
            f"claimed_by={AGENT_ID} reason="
            + encode_metadata_value("A required dependency is unavailable")
        ),
    )
    with state_file.open("a", encoding="utf-8") as stream:
        stream.write("\n".join(blocked) + "\n")

    from canonical_authority_fixture import advance_canonical_fixture_authority, read_fixture_todos
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    runtime = Path(json.loads(registry_path.read_text(encoding="utf-8"))["common_runtime_root"])
    advance_canonical_fixture_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=read_fixture_todos(state_file),
            handoff_mode="soft_claim"), operation_id="fixture-blocked-lane-added")
    payload = list_goal_todos(
        registry_path=registry_path,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
    )
    projected = next(
        item for item in payload["agent_todos"]["items"]
        if item["todo_id"] == "todo_agent_blocked"
    )
    assert projected["reason"] == "A required dependency is unavailable"


def test_explicit_done_filter_remains_a_full_detail_cold_path(
    tmp_path: Path,
) -> None:
    registry_path, _ = _write_fixture(tmp_path)

    payload = list_goal_todos(
        registry_path=registry_path,
        goal_id=GOAL_ID,
        role="agent",
        status="done",
        agent_id=AGENT_ID,
    )

    assert payload["todo_count"] == 220
    assert len(payload["todos"]) == 220
    assert len(payload["agent_todos"]["items"]) == 220
    assert "returned_todo_count" not in payload
    assert "todo_list_projection" not in payload


def test_todo_list_cli_and_render_preserve_errors_and_receipts_on_runtime_startup_failure(
    tmp_path: Path, monkeypatch: object
) -> None:
    import os
    import subprocess
    import sys

    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeStartupError

    fake_node = tmp_path / "version-only-node"
    fake_node.write_text("#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo v24.21.0; exit 0; fi\nexit 1\n", encoding="utf-8")
    fake_node.chmod(0o755)
    reg = tmp_path / "registry.json"
    reg.write_text('{"schema_version":1,"goals":[]}\n', encoding="utf-8")
    rt = tmp_path / "runtime"
    itmp = tmp_path / "tmp"
    itmp.mkdir()
    env = {**os.environ, "LOOPX_NODE_BIN": str(fake_node), "LOOPX_RUNTIME_ROOT": str(rt), "TMPDIR": str(itmp)}

    md_proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--registry", str(reg), "--runtime-root", str(rt), "todo", "list", "--goal-id", "missing-goal"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert md_proc.returncode == 1 and md_proc.stderr == ""
    assert "missing-goal" in md_proc.stdout
    assert "Host Render Diagnostic" in md_proc.stdout

    json_proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", "--registry", str(reg), "--runtime-root", str(rt), "todo", "list", "--goal-id", "missing-goal"],
        env=env, capture_output=True, text=True, check=False,
    )
    assert json_proc.returncode == 1
    assert json.loads(json_proc.stdout)["ok"] is False

    import loopx.control_plane.todos.markdown as todo_md_mod
    monkeypatch.setattr(  # type: ignore[attr-defined]
        todo_md_mod,
        "effect_runtime_result",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            EffectRuntimeStartupError("exited before ready", diagnostic_code="startup_failed")
        ),
    )
    committed = {
        "ok": True,
        "goal_id": GOAL_ID,
        "todo_id": "todo_committed_1",
        "status": "applied",
        "claim_operation_id": "op-claim-1",
        "provider_revision": "sqlite:abc:42",
        "rollout_event": {"event_id": "evt_1234", "event_kind": "todo_claim", "status": "applied"},
    }
    fallback = render_todo_markdown(committed)
    assert "todo_committed_1" in fallback
    assert "op-claim-1" in fallback
    assert "sqlite:abc:42" in fallback
    assert "evt_1234" in fallback
    assert "Host Render Diagnostic" in fallback
