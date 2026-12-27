from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
import threading

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.cli import main
from loopx.control_plane.coordination.goal_storage_initialization import initialize_goal_storage_target
from loopx.control_plane.testing.canary_harness import write_fixture_registry
from loopx.control_plane.todos.list_readback import list_goal_todos
from loopx.control_plane.work_items.suggestions_runtime import execute_goal_suggestions
from loopx.dreaming import record_dreaming_proposal_decision


def _bootstrap_promoted_goal(tmp_path: Path, provider: str) -> tuple[Path, Path, str]:
    project, runtime_root, goal_id = tmp_path / f"project-{provider}", tmp_path / f"runtime-{provider}", "goal-suggestions-e2e"
    state_file = project / ".codex" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    registry_path = project / ".loopx" / "registry.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n", encoding="utf-8")
    write_fixture_registry(
        project=project, runtime_root=runtime_root, registry_path=registry_path, goal_id=goal_id,
        domain="loopx-platform", adapter_kind="harness_self_improvement", registered_agents=["agy-cli"], quota_allowed_slots=None,
        extra_goal_fields={
            "creation_operation_id": f"goal-create:{goal_id}",
            "coordination": {
                "registered_agents": ["agy-cli"], "agent_model": "peer_v1",
                "storage_target": {"schema_version": "loopx_new_goal_storage_target_v1", "provider": provider, "handoff_mode": "soft_claim"},
            },
        },
    )
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    initialized = initialize_goal_storage_target(runtime_root, registry["goals"][0], registry_path=registry_path)
    assert initialized is not None and initialized.get("ok") is True
    return registry_path, runtime_root, goal_id


def _candidate(pid: str = "sug_card_1") -> dict[str, object]:
    return {
        "proposal_id": pid, "fingerprint": f"fp.{pid}", "source_kind": "oss_teardown", "evidence_level": "verified",
        "title": "Add visual-first draft card promotion",
        "problem_summary": "Read-only evidence cards require manual Todo creation.",
        "root_cause": "Core lacked a unified SuggestionProposal decision transition.",
        "proposed_solution": "Route card adopt and dreaming decide through one Core TS owner.",
        "target_layer": "product_capability",
        "draft": {
            "kind": "artifact_draft", "affected_artifacts": ["loopx/control_plane/work_items/suggestions.ts"],
            "verification_plan": "Run File and SQLite parity and HTTP integration tests.",
            "falsification_criterion": "Disable source if 2-week adoption rate drops below 30%.",
        },
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unified_card_and_dreaming_decide_promotion_and_http_guard(tmp_path: Path, provider: str) -> None:
    registry_path, runtime_root, goal_id = _bootstrap_promoted_goal(tmp_path, provider)

    propose_res = execute_goal_suggestions(
        registry_path=registry_path, goal_id=goal_id, operation="propose",
        parameters={"operation_id": "py-propose-1", "candidates": [_candidate("sug_1"), _candidate("sug_2")]},
    )
    assert propose_res["ok"] is True
    assert propose_res["accepted_proposal_ids"] == ["sug_1", "sug_2"]

    # Approving sug_1 via dreaming decide uses the exact same Core TS transition & Todo identity
    dream_res = record_dreaming_proposal_decision(
        registry_path=registry_path, runtime_root_override=str(runtime_root),
        goal_id=goal_id, proposal_id="sug_1", decision="approve",
        reason_summary="Verified root cause and bounded draft",
        todo_text="[P1] Implement unified suggestion decision owner",
        claimed_by="agy-cli", dry_run=False, sync_global=False,
    )
    assert dream_res["ok"] is True
    promoted_id = dream_res["dreaming_decision"]["promoted_todo_id"]
    assert promoted_id and promoted_id.startswith("todo_sug_")

    inspected = execute_goal_suggestions(registry_path=registry_path, goal_id=goal_id, operation="inspect")
    sug1 = next(p for p in inspected["proposals"] if p["proposal_id"] == "sug_1")
    assert sug1["status"] == "adopted"
    assert sug1["adopted_todo_id"] == promoted_id
    assert sug1["promoted_todo_id"] == promoted_id

    # Conflicting reject on already-adopted sug_1 fails closed across surfaces
    with pytest.raises(ValueError, match="already adopted"):
        record_dreaming_proposal_decision(
            registry_path=registry_path, runtime_root_override=str(runtime_root),
            goal_id=goal_id, proposal_id="sug_1", decision="reject",
            reason_summary="Too late", todo_text=None, claimed_by=None, dry_run=False, sync_global=False,
        )

    todos = list_goal_todos(registry_path=registry_path, runtime_root_arg=str(runtime_root), goal_id=goal_id, role="agent")
    assert any(t["todo_id"] == promoted_id for t in todos["todos"])

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path, server.runtime_root, server.runtime_root_override = registry_path, runtime_root, str(runtime_root)
    server.scan_roots, server.limit, server.selected_goal_id, server.verbose = [tmp_path], 20, None, False
    server.chat_store = ChatSessionStore(runtime_root, compact_on_init=False, startup_maintenance=False)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}/api/chat/goals/{goal_id}/suggestions"
        with urllib.request.urlopen(base_url) as resp:
            view = json.loads(resp.read().decode("utf-8"))
        assert view["ok"] is True and len(view["active_proposals"]) == 1

        bad_req = urllib.request.Request(
            base_url, data=json.dumps({"operation": "decide", "proposal_id": "sug_2", "decision": "dismiss"}).encode(),
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"}, method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req)
        assert exc_info.value.code == 403

        ok_req = urllib.request.Request(
            base_url, data=json.dumps({"operation": "decide", "proposal_id": "sug_2", "decision": "dismiss", "reason": "Duplicate"}).encode(),
            headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}", "X-LoopX-Local-Owner": "1"}, method="POST",
        )
        with urllib.request.urlopen(ok_req) as resp2:
            dismissed = json.loads(resp2.read().decode("utf-8"))
        assert dismissed["ok"] is True and dismissed["proposal_status"] == "dismissed"
        assert dismissed["dreaming_history_recorded"] is True and dismissed["dreaming_classification"] == "dreaming_proposal_rejected"

        index_rows = [
            json.loads(line)
            for line in (runtime_root / "goals" / goal_id / "runs" / "index.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert any(
            row.get("classification") == "dreaming_proposal_rejected"
            and row.get("dreaming_decision", {}).get("proposal_id") == "sug_2"
            for row in index_rows
        )
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_dreaming_cli_propose_list_and_historical_decision_import(
    tmp_path: Path,
    provider: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_path, runtime_root, goal_id = _bootstrap_promoted_goal(tmp_path, provider)
    runs_dir = runtime_root / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    prior_rows = [
        {"generated_at": "2026-12-25T00:00:00Z", "goal_id": goal_id, "classification": "state_refactor_warning",
         "recommended_action": "Consolidate duplicate status polling helpers.", "health_check": "signal 1/1"},
        {"generated_at": "2026-12-25T01:00:00Z", "goal_id": goal_id, "classification": "dreaming_refactor_warning",
         "recommended_action": "Review legacy dreaming proposal.", "summary": "Legacy refactor warning from Dreaming lane.",
         "dreaming": {"schema_version": "dreaming_proposal_v0", "proposal_id": "dreaming_legacy_approved", "proposal_type": "refactor_warning"}},
        {"generated_at": "2026-12-25T02:00:00Z", "goal_id": goal_id, "classification": "dreaming_proposal_approved",
         "recommended_action": "Promoted legacy dreaming proposal.",
         "dreaming_decision": {"schema_version": "dreaming_proposal_decision_v0", "proposal_id": "dreaming_legacy_approved",
                               "decision": "approve", "promoted_todo_id": "todo_legacy_77"},
         "source_dreaming_proposal": {"proposal_id": "dreaming_legacy_approved", "proposal_type": "refactor_warning",
                                      "summary": "Legacy refactor warning from Dreaming lane."}},
        {"generated_at": "2026-12-25T03:00:00Z", "goal_id": goal_id, "classification": "dreaming_exploration_proposal",
         "recommended_action": "Review open legacy dreaming proposal.", "summary": "Open historical Dreaming exploration proposal.",
         "dreaming": {"schema_version": "dreaming_proposal_v0", "proposal_id": "dreaming_legacy_open", "proposal_type": "exploration"}},
    ]
    with (runs_dir / "index.jsonl").open("w", encoding="utf-8") as handle:
        for row in prior_rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")

    # 1. `loopx dreaming list` projects historical Dreaming proposals and promoted_todo_id -> adopted_todo_id
    rc_list = main(["--format", "json", "--registry", str(registry_path), "dreaming", "list", "--goal-id", goal_id])
    assert rc_list == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["ok"] is True
    legacy_adopted = next(p for p in listed["proposals"] if p["proposal_id"] == "dreaming_legacy_approved")
    assert legacy_adopted["status"] == "adopted"
    assert legacy_adopted["adopted_todo_id"] == "todo_legacy_77"
    assert legacy_adopted["promoted_todo_id"] == "todo_legacy_77"
    assert any(p["proposal_id"] == "dreaming_legacy_open" for p in listed["active_proposals"])

    # 2. `loopx dreaming decide --dry-run` works cleanly on un-imported historical source_run of a promoted Goal
    rc_dry_decide = main([
        "--format", "json", "--registry", str(registry_path), "dreaming", "decide",
        "--goal-id", goal_id, "--proposal-id", "dreaming_legacy_open", "--decision", "approve",
        "--reason-summary", "Preview approval", "--todo-text", "[P1] Execute open dreaming card",
        "--dry-run", "--no-global-sync",
    ])
    assert rc_dry_decide == 0
    dry_decided = json.loads(capsys.readouterr().out)
    assert dry_decided["ok"] is True
    assert dry_decided["appended"] is False

    # 3. `loopx dreaming propose` mines compact run history into a durable SuggestionProposal card + Dreaming run
    rc_propose = main([
        "--format", "json", "--registry", str(registry_path), "dreaming", "propose",
        "--goal-id", goal_id, "--no-global-sync",
    ])
    assert rc_propose == 0
    proposed = json.loads(capsys.readouterr().out)
    assert proposed["ok"] is True
    assert len(proposed["accepted_proposal_ids"]) == 1
    mined_pid = proposed["accepted_proposal_ids"][0]
    assert proposed["side_effects"]["quota_spent"] is False
    assert proposed["side_effects"]["active_state_mutated"] is False

    # 4. Card-side adopt on the Dreaming-mined card promotes canonical Todo AND appends dreaming_proposal_approved
    adopted = execute_goal_suggestions(
        registry_path=registry_path, runtime_root_override=str(runtime_root),
        goal_id=goal_id, operation="decide",
        parameters={"proposal_id": mined_pid, "decision": "adopt", "claimed_by": "agy-cli"},
        sync_global=False,
    )
    assert adopted["ok"] is True
    assert adopted["dreaming_history_recorded"] is True
    assert adopted["dreaming_classification"] == "dreaming_proposal_approved"
    todos = list_goal_todos(registry_path=registry_path, runtime_root_arg=str(runtime_root), goal_id=goal_id, role="agent")
    assert any(t["todo_id"] == adopted["adopted_todo_id"] for t in todos["todos"])
