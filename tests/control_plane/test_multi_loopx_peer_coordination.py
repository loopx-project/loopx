"""End-to-end File & SQLite tests for Multi-LoopX layered peer awareness and optional pull.

Covers:
1. Opt-in `--include-titles` on `loopx shared-goal-alignment` (0 B default parity vs. path-redacted `compact_title`).
2. TypeScript-owned `project_shared_goal_sibling_peer_work` (`shared_goal_sibling_peer_work_v0`):
   single-agent 0 B short-circuit, active-lease & priority ranking, `continuous_monitor` exclusion,
   path redaction, 50-peer / 200-Todo `<= 600 B` guidance & `<= 240 B` signal hard ceilings, and explicit `off` disable.
3. Lark Managed Inbox `@mention` steering (`deliver_idle_mention` & `steer_running_inbox`):
   active-Turn `basis_digest` deduplication, same-ingress retry byte parity, and real SQLite outage fail-open degradation.
4. Bound Lark Goal Topic worker sessions (`answer_lark_goal_topic`):
   multi-agent worker guidance injection, session deduplication, and single-agent zero-byte parity.
5. Wide Peer Collaboration Inbox (`peers.read_inbox` / `manager-inbox read`):
   1-line `sibling_peer_signal` signpost pointing receivers to `--include-titles` optional pull without title dumps.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import contextlib
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from loopx.cli import main as cli_main
from loopx.control_plane.collaboration import peers as collaboration_peers
from loopx.control_plane.coordination import runtime_shadow
from loopx.control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from loopx.control_plane.goals.peer_coordination_digest_source import (
    SHARED_GOAL_SIBLING_PEER_SIGNAL_MAX_BYTES,
    SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES,
    SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA,
    clear_sibling_peer_work_dedup_cache,
    commit_sibling_peer_work_dedup_basis,
    format_shared_goal_sibling_peer_work_guidance,
    format_shared_goal_sibling_peer_work_signal,
    project_shared_goal_sibling_peer_work,
    resolve_steering_sibling_peer_work_guidance,
)
from loopx.control_plane.todos.todo_summary import canonical_todo_read_record, structured_todo_item
from loopx.extensions.lark import managed_inbox_steering as steering
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
from loopx.extensions.lark.goal_topic_runtime import answer_lark_goal_topic

GOAL_ID = "shared-multi-loopx-demo"


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="multi-loopx-peer-"):
        yield


@pytest.fixture(autouse=True)
def _reset_dedup_cache() -> Iterator[None]:
    clear_sibling_peer_work_dedup_cache()
    yield
    clear_sibling_peer_work_dedup_cache()


def _todo_record(**fields: object) -> dict[str, object]:
    raw = {
        "role": "agent",
        "source_section": "Agent Todo",
        "archive_state": "active",
        "done": False,
        "status": "open",
        **fields,
    }
    return canonical_todo_read_record(
        structured_todo_item(
            raw,
            role="agent",
            source_section="Agent Todo",
            archive_state="active",
            text_limit=None,
        )
    )


def _active_lease(todo_id: str, owner: str, *, epoch: int = 1) -> dict[str, object]:
    return {
        "schema_version": "task_lease_v0",
        "goal_id": GOAL_ID,
        "todo_id": todo_id,
        "status": "active",
        "expires_at": "2099-01-01T00:00:00Z",
        "owner": owner,
        "lease_epoch": epoch,
        "version": 1,
    }


def _setup_goal_fixture(
    root: Path,
    *,
    agents: tuple[str, ...],
    todos: list[dict[str, object]],
    leases: Sequence[dict[str, object]] = (),
    provider: str = "sqlite",
    coordination_extra: dict[str, Any] | None = None,
) -> dict[str, Path]:
    project = root / "project"
    runtime = root / "runtime"
    state_file = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        "---\nstatus: active\nupdated_at: 2026-12-11T09:00:00+00:00\n---\n\n# Multi-LoopX Fixture\n\n## Agent Todo\n\n",
        encoding="utf-8",
    )
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    coordination: dict[str, Any] = {
        "agent_model": "peer_v1",
        "registered_agents": list(agents),
        "agent_profiles": {
            aid: {
                "schema_version": "agent_profile_v1",
                "profile_role": "fixture",
                "scope": "public test",
            }
            for aid in agents
        },
        "write_scope": ["loopx/**"],
    }
    if coordination_extra:
        coordination.update(coordination_extra)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "domain": "control_plane",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_file.relative_to(project)),
                        "adapter": {
                            "kind": "fixture_connected_delivery_v0",
                            "status": "connected-delivery",
                        },
                        "quota": {"compute": 1.0, "window_hours": 24},
                        "coordination": coordination,
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    build_shadow = cast(Any, runtime_shadow).build_todo_runtime_shadow_projection
    projection = build_shadow(goal_id=GOAL_ID, todos=todos)
    if leases:
        projection["leases"] = list(leases)
    initialize_canonical_authority(
        runtime, GOAL_ID, projection, state_path=state_file, provider=provider
    )
    return {
        "project": project,
        "runtime": runtime,
        "registry": registry_path,
        "state_file": state_file,
    }


def _run_cli(argv: list[str]) -> tuple[int, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_main(argv)
    return int(code), out.getvalue()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_shared_goal_alignment_include_titles_is_opt_in_and_redacts_paths(
    tmp_path: Path, provider: str
) -> None:
    paths = _setup_goal_fixture(
        tmp_path / provider,
        agents=("worker-a", "supervisor-b"),
        todos=[
            _todo_record(
                todo_id="todo_peer_edit",
                claimed_by="supervisor-b",
                task_class="advancement_task",
                priority="P0",
                action_kind="refactor",
                task_domain="control_plane",
                target_key="steering",
                text="[P0] Refactor /srv/private/worktree/steering.py for https://github.com/loopx-project/loopx/pull/10879",
                index=1,
            )
        ],
        leases=[_active_lease("todo_peer_edit", "supervisor-b")],
        provider=provider,
    )
    base_cmd = [
        "--registry",
        str(paths["registry"]),
        "--runtime-root",
        str(paths["runtime"]),
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "worker-a",
    ]
    # 1. Default pull omits compact_title for strict 0-byte backward parity.
    code_default, out_default = _run_cli([*base_cmd, "--format", "json"])
    assert code_default == 0, out_default
    payload_default = json.loads(out_default)
    assert len(payload_default["peer_frontiers"]) == 1
    assert "compact_title" not in payload_default["peer_frontiers"][0]

    # 2. Opt-in --include-titles returns path-redacted compact_title while keeping public URLs intact.
    code_titled, out_titled = _run_cli([*base_cmd, "--include-titles", "--format", "json"])
    assert code_titled == 0, out_titled
    payload_titled = json.loads(out_titled)
    frontier = payload_titled["peer_frontiers"][0]
    assert frontier["lease_active"] is True
    assert "/srv/private" not in frontier["compact_title"]
    assert "<path>" in frontier["compact_title"]
    assert "https://github.com/loopx-project/loopx/pull/10879" in frontier["compact_title"]

    # 3. Markdown view renders title only when --include-titles is passed.
    _, md_default = _run_cli([*base_cmd, "--format", "markdown"])
    assert "title=" not in md_default
    _, md_titled = _run_cli([*base_cmd, "--include-titles", "--format", "markdown"])
    assert "title=" in md_titled
    assert "/srv/private" not in md_titled


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_ts_owned_sibling_peer_work_ranking_zero_overhead_and_stress_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    # Single-agent Goal returns None (0 B overhead).
    solo = _setup_goal_fixture(
        tmp_path / f"solo-{provider}",
        agents=("worker-a",),
        todos=[
            _todo_record(
                todo_id="todo_solo_1",
                claimed_by="worker-a",
                priority="P0",
                text="[P0] Solo agent work",
                index=1,
            )
        ],
        provider=provider,
    )
    assert (
        project_shared_goal_sibling_peer_work(
            registry_path=solo["registry"],
            runtime_root=solo["runtime"],
            goal_id=GOAL_ID,
            agent_id="worker-a",
        )
        is None
    )

    # Multi-agent Goal ranks leased ahead of unleased P0, excludes self/done/continuous_monitor.
    multi = _setup_goal_fixture(
        tmp_path / f"multi-{provider}",
        agents=("worker-a", "supervisor-b", "reviewer-c"),
        todos=[
            _todo_record(
                todo_id="todo_own_1",
                claimed_by="worker-a",
                priority="P0",
                text="[P0] Caller's own task",
                index=1,
            ),
            _todo_record(
                todo_id="todo_done_1",
                claimed_by="supervisor-b",
                priority="P0",
                status="done",
                done=True,
                text="[P0] Already completed task",
                index=2,
            ),
            _todo_record(
                todo_id="todo_cron_1",
                claimed_by="supervisor-b",
                task_class="continuous_monitor",
                priority="P0",
                text="[P0] Standing watch monitor",
                index=3,
            ),
            _todo_record(
                todo_id="todo_unleased_p0",
                claimed_by="reviewer-c",
                task_class="advancement_task",
                priority="P0",
                text="[P0] Unleased P0 review in /var/tmp/secret/review.py",
                index=4,
            ),
            _todo_record(
                todo_id="todo_leased_p1",
                claimed_by="supervisor-b",
                task_class="advancement_task",
                priority="P1",
                text="[P1] Actively leased edit in /opt/private/worktree/core.ts",
                index=5,
            ),
        ],
        leases=[_active_lease("todo_leased_p1", "supervisor-b")],
        provider=provider,
    )
    proj = project_shared_goal_sibling_peer_work(
        registry_path=multi["registry"],
        runtime_root=multi["runtime"],
        goal_id=GOAL_ID,
        agent_id="worker-a",
    )
    assert proj is not None
    assert proj["schema_version"] == SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA
    assert proj["read_only"] is True
    assert proj["grants_authority"] is False
    assert [row["todo_id"] for row in proj["items"]] == ["todo_leased_p1", "todo_unleased_p0"]
    assert proj["leased_sibling_todo_count"] == 1
    guidance = format_shared_goal_sibling_peer_work_guidance(proj)
    signal = format_shared_goal_sibling_peer_work_signal(proj)
    assert "`todo_leased_p1` [P1] supervisor-b leased:" in guidance
    assert "/opt/private" not in guidance and "/var/tmp/secret" not in guidance
    assert "<path>" in guidance
    assert len(guidance.encode("utf-8")) <= SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    assert len(signal.encode("utf-8")) <= SHARED_GOAL_SIBLING_PEER_SIGNAL_MAX_BYTES
    assert "--include-titles" in signal

    # Explicit env disable suppresses projection to None.
    monkeypatch.setenv("LOOPX_PEER_COORDINATION_DIGEST", "off")
    assert (
        project_shared_goal_sibling_peer_work(
            registry_path=multi["registry"],
            runtime_root=multi["runtime"],
            goal_id=GOAL_ID,
            agent_id="worker-a",
        )
        is None
    )
    monkeypatch.delenv("LOOPX_PEER_COORDINATION_DIGEST", raising=False)


def test_50_peers_200_todos_stress_strictly_obeys_600b_and_240b_ceilings(tmp_path: Path) -> None:
    agents = ("worker-a", *(f"peer-{idx:02d}" for idx in range(50)))
    todos = [
        _todo_record(
            todo_id=f"todo_stress_{idx:04d}",
            claimed_by=f"peer-{idx % 50:02d}",
            task_class="advancement_task",
            priority="P0" if idx % 3 == 0 else "P1",
            text=f"[P0] 多 Agent 协同高压防撞车长标题验证 /srv/secret/node_{idx}/engine.ts " * 3,
            index=idx + 1,
        )
        for idx in range(200)
    ]
    paths = _setup_goal_fixture(
        tmp_path / "stress",
        agents=agents,
        todos=todos,
        leases=[_active_lease("todo_stress_0017", "peer-17")],
        provider="sqlite",
    )
    proj = project_shared_goal_sibling_peer_work(
        registry_path=paths["registry"],
        runtime_root=paths["runtime"],
        goal_id=GOAL_ID,
        agent_id="worker-a",
    )
    assert proj is not None
    assert proj["items"][0]["todo_id"] == "todo_stress_0017"
    assert proj["items"][0]["lease_active"] is True
    assert proj["total_sibling_open_todos"] == 200
    guidance = format_shared_goal_sibling_peer_work_guidance(proj)
    signal = format_shared_goal_sibling_peer_work_signal(proj)
    assert len(guidance.encode("utf-8")) <= SHARED_GOAL_SIBLING_PEER_WORK_MAX_BYTES
    assert len(signal.encode("utf-8")) <= SHARED_GOAL_SIBLING_PEER_SIGNAL_MAX_BYTES
    assert "/srv/secret" not in guidance


def _write_inbox_cfg(project: Path) -> Path:
    inbox_cfg = project / ".loopx" / "config" / "updates-inbox.json"
    inbox_cfg.parent.mkdir(parents=True, exist_ok=True)
    inbox_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "route_key": "updates",
                "inbox_dir": ".loopx/inbox/updates",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "bot",
                    "sender_identity": "bot",
                    "bot_display_name": "Bot",
                    "bot_app_id": "cli_test",
                    "chat_id": "oc_updates",
                    "placement_policy": "source_context",
                },
            }
        ),
        encoding="utf-8",
    )
    return inbox_cfg


def test_lark_mention_idle_live_dedup_retry_parity_and_sqlite_outage_fail_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _setup_goal_fixture(
        tmp_path / "lark",
        agents=("worker-a", "supervisor-b"),
        todos=[
            _todo_record(
                todo_id="todo_peer_live",
                claimed_by="supervisor-b",
                task_class="advancement_task",
                priority="P0",
                text="[P0] Active sibling work on /srv/work/router.py",
                index=1,
            )
        ],
        leases=[_active_lease("todo_peer_live", "supervisor-b")],
        provider="sqlite",
    )
    project = paths["project"]
    runtime = paths["runtime"]
    registry_path = paths["registry"]
    inbox_cfg = _write_inbox_cfg(project)

    monkeypatch.setattr(
        steering,
        "_resolve_route_inbox",
        lambda _svc, _act, _route: (registry_path, runtime, {"control_plane": {}}, project, inbox_cfg),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda *_a, **_kw: None)
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda *_a, **_kw: None)
    monkeypatch.setattr(steering, "deliver_lark_markdown_reply", lambda *_a, **_kw: None)
    monkeypatch.setattr(steering, "_record_managed_delivery_binding", lambda *_a, **_kw: None)
    monkeypatch.setattr(steering, "_reconcile_turn_binding_if_terminal", lambda *_a, **_kw: [])

    # Verify same-ingress retry byte parity on dedup helper before testing live steering.
    g1, b1 = resolve_steering_sibling_peer_work_guidance(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id="worker-a",
        dedup_scope_key="scope-1",
        ingress_id="ing-1",
    )
    assert g1 is not None and b1 is not None
    commit_sibling_peer_work_dedup_basis(
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id="worker-a",
        dedup_scope_key="scope-1",
        basis_digest=b1,
        ingress_id="ing-1",
    )
    # Exact retry of ing-1 preserves identical guidance bytes; distinct ing-2 suppresses to None (0 B).
    g_retry, _ = resolve_steering_sibling_peer_work_guidance(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id="worker-a",
        dedup_scope_key="scope-1",
        ingress_id="ing-1",
    )
    assert g_retry == g1
    g_next, _ = resolve_steering_sibling_peer_work_guidance(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id="worker-a",
        dedup_scope_key="scope-1",
        ingress_id="ing-2",
    )
    assert g_next is None

    now_utc = datetime.now(UTC)
    turn_started_iso = (now_utc - timedelta(seconds=20)).isoformat().replace("+00:00", "Z")
    ev1_iso = (now_utc - timedelta(seconds=4)).isoformat().replace("+00:00", "Z")
    ev2_iso = (now_utc - timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_live_1",
                    "message_id": "om_live_1",
                    "route_key": "updates",
                    "sender_type": "user",
                    "content": "@Bot first live steer",
                    "received_at": ev1_iso,
                    "created_at": ev1_iso,
                    "mentions": [{"name": "Bot", "id": {"open_id": "cli_test"}}],
                },
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_live_2",
                    "message_id": "om_live_2",
                    "route_key": "updates",
                    "sender_type": "user",
                    "content": "@Bot second live steer unchanged",
                    "received_at": ev2_iso,
                    "created_at": ev2_iso,
                    "mentions": [{"name": "Bot", "id": {"open_id": "cli_test"}}],
                },
            ],
            live_received_at_ms=int((now_utc - timedelta(seconds=2)).timestamp() * 1000),
            execute=True,
        )["accepted_count"]
        == 2
    )
    actor = {
        "goal_id": GOAL_ID,
        "agent_id": "worker-a",
        "session_id": "sid_1",
        "workspace_path": str(project),
    }
    run_session = {
        "session_id": "sid_1",
        "goal_id": GOAL_ID,
        "managed_agent_id": "worker-a",
        "continue_goal": True,
        "continuation_reply_route": "updates",
        "active_turn_id": "t_run_1",
        "adapter_kind": "ark_managed_agent",
    }
    run_turn = {
        "turn_id": "t_run_1",
        "upstream_turn_id": "up_run_1",
        "status": "running",
        "created_at": turn_started_iso,
        "started_at": turn_started_iso,
        "loopx_request": {"work_kind": "native_turn", "actor": actor},
    }
    run_service = Mock()
    run_service.store.load_session.return_value = run_session
    run_service.store.load_turn.return_value = run_turn
    run_service.store.turn_for_client.return_value = None
    run_service.store.steering_receipt.return_value = None
    run_service.controller.adapters = {}
    run_service.controller.enqueue_turn.return_value = ({"turn_id": "t_q_1", "origin": "lark"}, True)

    observations: dict[str, tuple[str, float, object]] = {}
    steering.steer_running_inbox(run_service, run_session, run_turn, observations)
    assert run_service.controller.enqueue_turn.call_count == 2
    first_msg = run_service.controller.enqueue_turn.call_args_list[0].kwargs["message"]
    second_msg = run_service.controller.enqueue_turn.call_args_list[1].kwargs["message"]
    assert "Shared-Goal sibling peers own open Todos" in first_msg
    assert "`todo_peer_live` [P0] supervisor-b leased:" in first_msg
    # Second consecutive steer on the same active Turn suppresses duplicate sibling block (0 B).
    assert "Shared-Goal sibling peers own open Todos" not in second_msg
    assert "@Bot second live steer unchanged" in second_msg

    # Real SQLite authority outage (missing sqlite files) degrades fail-open without blocking idle mention delivery.
    for sqlite_file in runtime.rglob("*.sqlite*"):
        if sqlite_file.is_file():
            sqlite_file.unlink()
    ev_outage_iso = (now_utc + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_idle_outage",
                    "message_id": "om_idle_outage",
                    "route_key": "updates",
                    "sender_type": "user",
                    "content": "@Bot idle mention during real sqlite outage",
                    "received_at": ev_outage_iso,
                    "created_at": ev_outage_iso,
                    "mentions": [{"name": "Bot", "id": {"open_id": "cli_test"}}],
                }
            ],
            live_received_at_ms=int((now_utc + timedelta(seconds=1)).timestamp() * 1000),
            execute=True,
        )["accepted_count"]
        == 1
    )
    idle_service = Mock()
    idle_service.store.load_session.return_value = {
        "session_id": "sid_idle",
        "goal_id": GOAL_ID,
        "managed_agent_id": "worker-a",
        "continue_goal": True,
        "continuation_reply_route": "updates",
        "active_turn_id": None,
    }
    idle_service.store.queued_turns.return_value = []
    idle_service.store.turn_for_client.return_value = None
    idle_service.store.steering_receipt.return_value = None
    idle_service.controller.enqueue_turn.return_value = ({"turn_id": "t_idle_1", "origin": "lark"}, True)

    delivered = steering.deliver_idle_mention(
        idle_service,
        {**actor, "session_id": "sid_idle"},
        "updates",
    )
    assert delivered == {"turn_id": "t_idle_1", "origin": "lark"}
    assert idle_service.controller.enqueue_turn.call_count == 1
    idle_msg = idle_service.controller.enqueue_turn.call_args.kwargs["message"]
    assert "Shared-Goal sibling peers" not in idle_msg
    assert "@Bot idle mention during real sqlite outage" in idle_msg

    # Explicit LocalCoordinationAuthorityUnavailable raised by effect runtime also degrades cleanly.
    def _raise_authority_unavailable(*_a: object, **_kw: object) -> object:
        raise LocalCoordinationAuthorityUnavailable(
            "authority unavailable",
            code="local_authority_provider_missing",
            payload={"reason_code": "local_authority_provider_missing"},
        )

    monkeypatch.setattr(
        "loopx.control_plane.goals.peer_coordination_digest_source.effect_runtime_result",
        _raise_authority_unavailable,
    )
    assert (
        project_shared_goal_sibling_peer_work(
            registry_path=registry_path,
            runtime_root=runtime,
            goal_id=GOAL_ID,
            agent_id="worker-a",
        )
        is None
    )


def test_goal_topic_worker_route_injects_and_dedups_multi_agent_guidance(tmp_path: Path) -> None:
    paths = _setup_goal_fixture(
        tmp_path / "topic",
        agents=("worker-a", "supervisor-b"),
        todos=[
            _todo_record(
                todo_id="todo_topic_peer",
                claimed_by="supervisor-b",
                task_class="advancement_task",
                priority="P0",
                text="[P0] Peer editing topic worker pipeline",
                index=1,
            )
        ],
        leases=[_active_lease("todo_topic_peer", "supervisor-b")],
        provider="sqlite",
    )
    enqueued_messages: list[str] = []

    def _enqueue_turn(**kwargs: Any) -> tuple[dict[str, Any], bool]:
        enqueued_messages.append(str(kwargs["message"]))
        return {"turn_id": f"turn_{len(enqueued_messages)}", "status": "completed", "response": {"message": "ok"}}, True

    session_obj = {
        "session_id": "topic-session-1",
        "goal_id": GOAL_ID,
        "agent_id": "worker-a",
        "channel_id": f"goal.{GOAL_ID}",
        "status": "ready",
        "active_turn_id": None,
    }
    controller = SimpleNamespace(
        registry_path=paths["registry"],
        coordination_runtime_root=paths["runtime"],
        store=SimpleNamespace(
            load_session=lambda sid: session_obj if sid == "topic-session-1" else None,
            load_turn=lambda _sid, tid: {"turn_id": tid, "status": "completed", "response": {"message": "ok"}},
        ),
        enqueue_turn=_enqueue_turn,
        wait_for_turn=lambda **_kw: {"turn_id": "turn_done", "status": "completed", "response": {"message": "ok"}},
    )
    base_route = {
        "schema_version": "lark_goal_topic_route_v0",
        "goal_id": GOAL_ID,
        "agent_id": "worker-a",
        "conversation_kind": "goal",
        "ingress_mode": "session_queue",
        "session_id": "topic-session-1",
        "topic_root_message_id": "om_topic_root_1",
        "app_ref": "cli_topic_app",
        "target_ref": "topic_target",
        "connection_id": "conn_1",
    }
    answer_lark_goal_topic(
        route={**base_route, "message_id": "om_topic_msg_1"},
        text="请检查当前入口实现",
        runtime_controller=cast(Any, controller),
        work_dir=paths["project"],
        objective="Demo Goal",
    )
    answer_lark_goal_topic(
        route={**base_route, "message_id": "om_topic_msg_2"},
        text="顺便补一条追问",
        runtime_controller=cast(Any, controller),
        work_dir=paths["project"],
        objective="Demo Goal",
    )
    assert len(enqueued_messages) == 2
    assert "Shared-Goal sibling peers own open Todos" in enqueued_messages[0]
    assert "`todo_topic_peer` [P0] supervisor-b leased:" in enqueued_messages[0]
    # Unchanged follow-up in the same Goal Topic session omits duplicate 600B block.
    assert "Shared-Goal sibling peers own open Todos" not in enqueued_messages[1]


def test_peer_collaboration_inbox_attaches_1_line_signal_without_title_dump(tmp_path: Path) -> None:
    paths = _setup_goal_fixture(
        tmp_path / "inbox",
        agents=("worker-a", "supervisor-b", "verifier-c"),
        todos=[
            _todo_record(
                todo_id="todo_secret_peer",
                claimed_by="verifier-c",
                task_class="advancement_task",
                priority="P0",
                text="[P0] DISTINCT_SECRET_TITLE_SHOULD_NOT_DUMP_INLINE",
                index=1,
            )
        ],
        leases=[_active_lease("todo_secret_peer", "verifier-c")],
        provider="sqlite",
    )
    read_inbox_fn = cast(Any, collaboration_peers).read_inbox
    peer_request_fn = cast(Any, collaboration_peers).request
    # Empty inbox omits sibling_peer_signal completely.
    empty_read = read_inbox_fn(
        paths["runtime"],
        paths["registry"],
        GOAL_ID,
        "supervisor-b",
        workspace=paths["project"],
    )
    assert "sibling_peer_signal" not in empty_read

    # Peer request from worker-a -> supervisor-b while verifier-c holds an open leased Todo.
    peer_request_fn(
        paths["runtime"],
        paths["registry"],
        GOAL_ID,
        "worker-a",
        "supervisor-b",
        "op-review-1",
        {
            "schema_version": "collaboration_brief_v0",
            "purpose": "Review multi-agent routing behavior",
            "context": "Need independent validation before creating a follow-up Todo.",
            "constraints": ["Keep read-only boundaries intact"],
            "inputs": [],
            "acceptance": ["Verify whether overlapping Todo exists"],
            "return_requirement": "Return findings via manager-inbox report",
        },
        None,
    )
    inbox = read_inbox_fn(
        paths["runtime"],
        paths["registry"],
        GOAL_ID,
        "supervisor-b",
        workspace=paths["project"],
    )
    assert len(inbox["items"]) == 1
    sig = inbox.get("sibling_peer_signal")
    assert isinstance(sig, dict)
    assert sig["schema_version"] == SHARED_GOAL_SIBLING_PEER_WORK_SCHEMA
    assert sig["read_only"] is True
    assert sig["grants_authority"] is False
    assert sig["total_sibling_open_todos"] == 1
    assert sig["leased_sibling_todo_count"] == 1
    assert "--include-titles" in sig["pull_command"]
    assert "Shared-Goal peer activity:" in inbox["followthrough"]
    # Title text itself is never dumped inline into the collaboration inbox!
    assert "DISTINCT_SECRET_TITLE_SHOULD_NOT_DUMP_INLINE" not in json.dumps(inbox)
