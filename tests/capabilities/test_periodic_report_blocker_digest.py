from __future__ import annotations

import json
from ipaddress import IPv4Address
from pathlib import Path
from urllib.parse import urlencode

import pytest

from loopx.capabilities.periodic_report import (
    BLOCKER_DIGEST_PRESET_ID,
    BLOCKER_DIGEST_SCHEMA,
    build_goal_blocker_digest,
    build_periodic_report_preset_activation,
    resolve_periodic_report_profile_preset,
)
from loopx.cli import main
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "blocker-digest-rt-"):
        yield


def _setup_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    goal_id: str = "demo-goal",
    provider: str = "sqlite",
) -> tuple[Path, Path]:
    runtime_root = tmp_path / "runtime"
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_file.write_text(
        "# Demo Goal\n\n## User Todo\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "status": "active",
                        "goal_instance_id": f"{goal_id}-instance",
                        "domain": "engineering",
                        "adapter": {"kind": "generic"},
                        "repo": str(tmp_path),
                        "state_file": state_file.name,
                        "coordination": {"registered_agents": ["worker-alpha"]},
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime_root,
        goal_id,
        build_todo_runtime_shadow_projection(
            goal_id=goal_id,
            handoff_mode="soft_claim",
            todos=[],
        ),
        state_path=state_file,
        provider=provider,
    )
    return registry_path, runtime_root


def test_blocker_digest_preset_and_aliases_are_deterministic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    canonical = resolve_periodic_report_profile_preset(BLOCKER_DIGEST_PRESET_ID)
    for alias in ("blocker-digest", "daily-blocker-digest", "daily-blockers"):
        assert resolve_periodic_report_profile_preset(alias) == canonical
    assert canonical["profile_id"] == "blocker_digest"
    assert canonical["trigger_policy"]["enabled_kinds"] == ["cadence_due", "manual"]
    assert canonical["source_bindings"][0]["adapter_id"] == "goal_blockers_v0"

    activation = build_periodic_report_preset_activation("daily-blockers")
    assert activation["profile_preset"]["resolved_id"] == BLOCKER_DIGEST_PRESET_ID
    contract = activation["interaction_contract"]
    assert contract["execution_mode"] == "deterministic"
    assert contract["llm_turn_required"] is False
    assert contract["suppress_when_empty_default"] is True
    assert contract["auto_mention_allowed"] is False
    assert contract["external_write_allowed"] is False

    rc = main(["--format", "json", "periodic-report", "inspect-profile", "--preset", "blocker-digest"])
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["profile"]["profile_id"] == "blocker_digest"
    assert cli_payload["interaction_contract"]["execution_mode"] == "deterministic"


def test_blocker_digest_partitions_blockers_excludes_passive_reviews_and_scrubs_private_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    goal_id = "demo-goal"
    registry_path, runtime_root = _setup_goal(tmp_path, monkeypatch, goal_id=goal_id)
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }

    # Exercise two RFC 1918 ranges without embedding host addresses in tracked text.
    review_host = str(IPv4Address(bytes((10, 20, 30, 40))))
    upstream_host = str(IPv4Address(bytes((192, 168, 1, 55))))
    deferred_created = add_goal_todo(
        **common,
        role="agent",
        priority="P0",
        text=f"Wait for external review at /Users/alice/private/repo on {review_host}:8080",
    )
    update_goal_todo(
        **common,
        todo_id=deferred_created["todo"]["todo_id"],
        role="agent",
        status="deferred",
        resume_when="pr_merged:#42",
        reason=f"Waiting on upstream review for /home/bob/secrets/config.env at {upstream_host}",
    )

    blocked_created = add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Refresh staging credential before rerunning live verification",
    )
    password_field = urlencode({"password": "x"})
    update_goal_todo(
        **common,
        todo_id=blocked_created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason=(
            "Staging OAuth token expired; Bearer demo1234; "
            f'api-key="demo value_tail"; {password_field}; retry later'
        ),
    )

    add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Implement deterministic unit tests",
    )
    add_goal_todo(
        **common,
        role="user",
        priority="P1",
        task_class="user_action",
        action_kind="review_periodic_report",
        text="Review weekly progress report",
    )
    add_goal_todo(
        **common,
        role="user",
        priority="P0",
        task_class="user_gate",
        action_kind="approval",
        blocks_agent="worker-alpha",
        text="Approve production rollout window",
    )

    now_iso = "2026-12-17T02:00:00Z"
    first = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now=now_iso,
    )
    second = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now=now_iso,
    )
    assert first == second
    assert first["schema_version"] == BLOCKER_DIGEST_SCHEMA
    assert first["execution_mode"] == "deterministic"
    assert first["should_deliver"] is True
    assert first["suppression_reason"] is None
    assert first["external_write_allowed"] is False
    assert first["mentions"] == []
    assert first["digest_sha256"].startswith("sha256:")
    assert first["counts"] == {
        "total_blockers": 3,
        "blocked_agent_todos": 2,
        "open_user_gates": 1,
        "passive_review_todos": 1,
        "executable_agent_todos": 1,
    }

    # P0 deferred blocker sorts ahead of P1 blocked todo; age_days reflects created_at.
    assert [entry["priority"] for entry in first["blocked_agent_todos"]] == ["P0", "P1"]
    assert first["blocked_agent_todos"][0]["resume_when"] == "pr_merged:#42"
    assert isinstance(first["blocked_agent_todos"][0]["age_days"], float)
    assert isinstance(first["blocked_agent_todos"][0]["stale_days"], float)

    # Public-safety boundary must scrub local paths and private IP addresses.
    serialized = json.dumps(first, ensure_ascii=False)
    assert "/Users/alice" not in serialized
    assert "/home/bob" not in serialized
    assert review_host not in serialized
    assert upstream_host not in serialized

    # Per-section truncation limit.
    truncated = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now=now_iso,
        max_items_per_section=1,
    )
    assert len(truncated["blocked_agent_todos"]) == 1
    assert truncated["blocked_agent_truncated_count"] == 1
    assert truncated["digest_sha256"] == first["digest_sha256"]

    # CLI JSON & ZH Markdown smoke.
    rc_json = main(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "periodic-report",
            "blocker-digest",
            "--goal-id",
            goal_id,
            "--now",
            now_iso,
        ]
    )
    assert rc_json == 0
    cli_json = json.loads(capsys.readouterr().out)
    assert cli_json["digest_sha256"] == first["digest_sha256"]

    rc_md = main(
        [
            "--format",
            "markdown",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "periodic-report",
            "blocker-digest",
            "--goal-id",
            goal_id,
            "--now",
            now_iso,
            "--locale",
            "zh",
        ]
    )
    assert rc_md == 0
    md_out = capsys.readouterr().out
    assert "周期卡点汇总" in md_out
    assert "pr_merged:#42" in md_out
    assert "/Users/alice" not in md_out
    assert "<at " not in md_out
    for output in (serialized, json.dumps(cli_json), md_out):
        assert "Staging OAuth token expired" in output
        assert "demo1234" not in output
        assert "value_tail" not in output
        assert password_field not in output
        assert "retry later" in output


def test_blocker_digest_suppresses_empty_goal_even_with_passive_reviews(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, runtime_root = _setup_goal(tmp_path, monkeypatch, goal_id="quiet-goal")
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": "quiet-goal",
        "agent_id": "worker-alpha",
    }
    add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Active runnable engineering task",
    )
    add_goal_todo(
        **common,
        role="user",
        priority="P1",
        task_class="user_action",
        action_kind="review_periodic_report",
        text="Passive report reading item",
    )

    suppressed = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id="quiet-goal",
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
    )
    assert suppressed["counts"]["total_blockers"] == 0
    assert suppressed["counts"]["passive_review_todos"] == 1
    assert suppressed["counts"]["executable_agent_todos"] == 1
    assert suppressed["should_deliver"] is False
    assert suppressed["suppression_reason"] == "empty_blockers"

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "periodic-report",
            "blocker-digest",
            "--goal-id",
            "quiet-goal",
            "--now",
            "2026-12-17T02:00:00Z",
            "--include-empty",
        ]
    )
    assert rc == 0
    included = json.loads(capsys.readouterr().out)
    assert included["should_deliver"] is True
    assert included["suppression_reason"] is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_blocker_digest_order_and_hash_are_clock_invariant_across_rounding_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    from tests.control_plane.canonical_authority_fixture import (
        advance_canonical_fixture_authority,
    )

    goal_id = f"clock-invariant-{provider}"
    registry_path, runtime_root = _setup_goal(
        tmp_path, monkeypatch, goal_id=goal_id, provider=provider
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    first_created = add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Older blocked task",
    )
    second_created = add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Newer blocked task",
    )
    update_goal_todo(
        **common,
        todo_id=first_created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on upstream review A",
    )
    update_goal_todo(
        **common,
        todo_id=second_created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on upstream review B",
    )

    from loopx.control_plane.coordination.local_authority import (
        read_canonical_todos_if_promoted,
    )

    source = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id=goal_id
    )
    older_id = "todo_" + ("b" * 24)
    newer_id = "todo_" + ("a" * 24)
    raw_rows = source["todos"]
    rewritten = []
    for row in raw_rows:
        if row["todo_id"] == first_created["todo"]["todo_id"]:
            rewritten.append(
                {
                    **row,
                    "todo_id": older_id,
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-01T00:00:00Z",
                }
            )
        elif row["todo_id"] == second_created["todo"]["todo_id"]:
            rewritten.append(
                {
                    **row,
                    "todo_id": newer_id,
                    "created_at": "2026-01-01T01:00:00Z",
                    "updated_at": "2026-01-01T01:00:00Z",
                }
            )
        else:
            rewritten.append(row)
    projection = build_todo_runtime_shadow_projection(
        goal_id=goal_id, handoff_mode="soft_claim", todos=rewritten
    )
    advance_canonical_fixture_authority(
        runtime_root,
        goal_id,
        projection,
        operation_id=f"clock-invariant-seed-{provider}",
    )

    observed_first_ids: list[str] = []
    observed_digests: list[str] = []
    for stamp in (
        "2026-12-17T01:30:00Z",
        "2026-12-17T02:30:00Z",
        "2026-12-17T04:00:00Z",
    ):
        rc = main(
            [
                "--format",
                "json",
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                "periodic-report",
                "blocker-digest",
                "--goal-id",
                goal_id,
                "--max-items",
                "1",
                "--now",
                stamp,
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        observed_first_ids.append(payload["blocked_agent_todos"][0]["todo_id"])
        observed_digests.append(payload["digest_sha256"])

    assert observed_first_ids == [older_id, older_id, older_id]
    assert len(set(observed_digests)) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_blocker_digest_excludes_future_continuous_monitor_from_executable_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    goal_id = f"future-monitor-{provider}"
    registry_path, runtime_root = _setup_goal(
        tmp_path, monkeypatch, goal_id=goal_id, provider=provider
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    blocked = add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Blocked external dependency",
    )
    update_goal_todo(
        **common,
        todo_id=blocked["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on external review",
    )
    add_goal_todo(
        **common,
        role="agent",
        priority="P2",
        task_class="continuous_monitor",
        monitor_metadata={
            "watch_only": True,
            "cadence": "30m",
            "next_due_at": "2099-01-01T00:00:00Z",
        },
        text="Future watch-only monitor",
    )

    before_advancement = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
    )
    assert before_advancement["counts"]["blocked_agent_todos"] == 1
    assert before_advancement["counts"]["executable_agent_todos"] == 0

    # When evaluation time reaches or passes next_due_at, the due monitor is counted.
    when_monitor_due = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2099-01-01T00:00:00Z",
    )
    assert when_monitor_due["counts"]["executable_agent_todos"] == 1

    # Adding one runnable advancement task yields exactly 1 runnable item before 2099.
    add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        task_class="advancement_task",
        text="Concrete runnable engineering task",
    )
    with_advancement = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
    )
    assert with_advancement["counts"]["executable_agent_todos"] == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    ("next_due_at", "expires_at", "expected_executable"),
    [
        ("2026-01-01", None, 1),
        ("2026-01-01T00:00:00Z", None, 1),
        ("2025-01-01T00:00:00Z", "2026-01-01", 0),
        ("2025-01-01T00:00:00Z", "2026-01-01T00:00:00Z", 0),
    ],
)
def test_blocker_digest_matches_scheduler_monitor_date_only_and_utc_midnight_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    next_due_at: str,
    expires_at: str | None,
    expected_executable: int,
) -> None:
    goal_id = f"monitor-date-parity-{provider}"
    registry_path, runtime_root = _setup_goal(
        tmp_path, monkeypatch, goal_id=goal_id, provider=provider
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    blocked = add_goal_todo(
        **common,
        role="agent",
        priority="P1",
        text="Blocked dependency for visible digest",
    )
    update_goal_todo(
        **common,
        todo_id=blocked["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on external gate",
    )
    monitor_metadata: dict[str, object] = {
        "watch_only": True,
        "cadence": "24h",
        "next_due_at": next_due_at,
        "target_key": "demo",
    }
    if expires_at is not None:
        monitor_metadata["expires_at"] = expires_at
    add_goal_todo(
        **common,
        role="agent",
        priority="P2",
        task_class="continuous_monitor",
        action_kind="monitor",
        claimed_by="worker-alpha",
        monitor_metadata=monitor_metadata,
        text="Scheduled monitor with date-only or UTC-midnight timestamps",
    )

    digest = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T04:00:00Z",
        max_items_per_section=1,
    )
    assert digest["counts"]["blocked_agent_todos"] == 1
    assert digest["counts"]["executable_agent_todos"] == expected_executable


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    (
        "task_class",
        "action_kind",
        "blocks_agent",
        "expected_gates",
        "expected_passive_reviews",
        "expected_should_deliver",
    ),
    [
        ("user_action", "reminder", None, 0, 0, False),
        ("user_gate", "approval", "worker-alpha", 1, 0, True),
        ("user_action", "review_periodic_report", None, 0, 1, False),
        ("user_gate", "review_periodic_report", "worker-alpha", 1, 0, True),
    ],
)
def test_blocker_digest_classifies_user_gates_and_nonblocking_reminders_with_canonical_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    task_class: str,
    action_kind: str,
    blocks_agent: str | None,
    expected_gates: int,
    expected_passive_reviews: int,
    expected_should_deliver: bool,
) -> None:
    from loopx.control_plane.todos.user_gate import is_user_gate_todo_item

    goal_id = f"user-gate-matrix-{provider}"
    registry_path, runtime_root = _setup_goal(
        tmp_path, monkeypatch, goal_id=goal_id, provider=provider
    )
    created = add_goal_todo(
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        goal_id=goal_id,
        agent_id="worker-alpha",
        role="user",
        priority="P1",
        task_class=task_class,
        action_kind=action_kind,
        blocks_agent=blocks_agent,
        text=f"User todo ({task_class}/{action_kind})",
    )
    stored_todo = dict(created["todo"])
    assert is_user_gate_todo_item(stored_todo) is (expected_gates == 1)

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "periodic-report",
            "blocker-digest",
            "--goal-id",
            goal_id,
            "--now",
            "2026-12-17T04:00:00Z",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["open_user_gates"] == expected_gates
    assert payload["counts"]["passive_review_todos"] == expected_passive_reviews
    assert payload["counts"]["total_blockers"] == expected_gates
    assert payload["should_deliver"] is expected_should_deliver
    assert (payload["suppression_reason"] is None) is expected_should_deliver


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    ("acceptance_enabled", "expected_executable"),
    [
        (False, 1),
        (True, 0),
    ],
    ids=["acceptance-disabled", "acceptance-hold-unbound"],
)
def test_blocker_digest_respects_goal_acceptance_guard_for_executable_agent_todos(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider: str,
    acceptance_enabled: bool,
    expected_executable: int,
) -> None:
    """An open agent todo held by goal_acceptance_guard must not be counted as executable."""
    import hashlib

    from loopx.control_plane.coordination.local_authority import (
        read_canonical_todo_fields_if_promoted,
    )
    from loopx.control_plane.coordination.local_authority_shadow_projection import canonical_bytes
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.summary_item import todo_summary_source_items
    from loopx.control_plane.todos.todo_semantics import todo_item_is_actionable_open

    state = tmp_path / "state.md"
    state.write_text("# Goal\n\n## Agent Todo\n\n- [ ] Stale display work\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    goal = {
        "id": "goal-a",
        "repo": str(tmp_path),
        "state_file": str(state),
        "domain": "software",
        "adapter": {"kind": "read_only_project_map_v0"},
    }
    records = [
        {
            "schema_version": "todo_item_v0",
            "todo_id": "todo_work",
            "index": 1,
            "role": "agent",
            "status": "open",
            "done": False,
            "text": "Configured work",
            "task_class": "advancement_task",
            "archive_state": "active",
            "source_section": "Agent Todo",
        }
    ]
    projection = build_todo_runtime_shadow_projection(goal_id=goal["id"], todos=records)
    if acceptance_enabled:
        document = {
            "objective": "Deliver a verified result",
            "non_goals": [],
            "bindings": [],
            "criteria": [
                {
                    "id": "criterion-a",
                    "description": "The check passes",
                    "validation_argv": ["true"],
                    "validation_timeout_seconds": 5,
                    "validation_files": [],
                }
            ],
        }
        projection["goal_acceptance"] = {
            "schema_version": "loopx_goal_acceptance_v0",
            "enabled": True,
            "revision": 1,
            "digest": hashlib.sha256(canonical_bytes(document)).hexdigest(),
            "document": document,
            "bindings": [],
            "verification": None,
        }
    initialize_canonical_authority(runtime, goal["id"], projection, state_path=state, provider=provider)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": [goal]}),
        encoding="utf-8",
    )

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "periodic-report",
            "blocker-digest",
            "--goal-id",
            goal["id"],
            "--now",
            "2026-12-17T12:00:00Z",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"]["executable_agent_todos"] == expected_executable

    fields = read_canonical_todo_fields_if_promoted(runtime_root=runtime, goal_id=goal["id"])
    work_items = [
        item
        for item in todo_summary_source_items(fields["agent_todos"])
        if item.get("todo_id") == "todo_work"
    ]
    assert len(work_items) == 1
    assert todo_item_is_actionable_open(work_items[0]) is (expected_executable == 1)
