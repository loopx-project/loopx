"""Both planning entry points must offer work the same actor can start now."""

import json

import pytest

from canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from test_quota_execution_preparation import AGENT, GOAL, TODO, _lease, _run, _todo, run_json_cli_result


@pytest.fixture(scope="module", autouse=True)
def _sqlite(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "quota-portfolio"):
        yield


def _decision(project, *args):
    return run_json_cli_result(
        *args, registry_path=project / "registry.json", runtime_root=project / "runtime",
    )


def _turn(project, name, *extra):
    code, plan = _decision(
        project, "turn", "plan", "--goal-id", GOAL, "--agent-id", AGENT, "--host", "generic-cli",
        "--include-transaction-detail", "--turn-instance-id", "plan-" + name, *extra,
    )
    if code:
        assert plan.get("error_code") == "action_selection_required", plan
        return plan
    return plan.get("work_contract", plan)


def _quota(project, *extra):
    code, packet = _decision(project, "quota", "should-run", "--goal-id", GOAL,
                             "--agent-id", AGENT, "--runtime-profile", "antigravity_app", *extra)
    assert code == 0, packet
    return packet


def _snapshot(project):
    return read_canonical_todos_if_promoted(runtime_root=project / "runtime", goal_id=GOAL, include_leases=True)


def _sibling(index):
    return {**_todo(), "todo_id": f"todo_neighbor_{index}", "index": index, "priority": "P2",
            "text": f"Verify independent work item {index}."}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("holder", [AGENT, "agent-b"])
def test_new_portfolio_omits_execution_holds_before_ranking(tmp_path, monkeypatch, provider, holder):
    # The highest-priority entry is already occupied. Even the only lower
    # priority alternative must remain executable without a choice round.
    alternate = _sibling(2)
    lease = {**_lease(owner=holder), "idempotency_key": "inflight-operation"}
    bootstrap = _run(tmp_path, monkeypatch, provider, [lease], todos=[_todo(), alternate])
    before = _snapshot(tmp_path)
    for result in (bootstrap, _turn(tmp_path, "one-free"), _quota(tmp_path)):
        assert result["selected_todo"]["todo_id"] == alternate["todo_id"]
        assert result["execution_preparation"]["state"] == "claim_required"
        assert not (result.get("action_portfolio") or {}).get("suggested_actions")
        assert lease["idempotency_key"] not in json.dumps(result)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_saturated_portfolio_waits_and_reopens_after_release(tmp_path, monkeypatch, provider):
    alternate = _sibling(2)
    occupied = _lease()
    sibling = {**occupied, "todo_id": alternate["todo_id"], "idempotency_key": "other-execution"}
    _run(tmp_path, monkeypatch, provider, [occupied, sibling], todos=[_todo(), alternate])
    before = _snapshot(tmp_path)
    for result in (_turn(tmp_path, "occupied"), _quota(tmp_path)):
        assert not result["should_run"] and not result.get("selected_todo")
        assert not result["normal_delivery_allowed"]
        assert not result.get("action_portfolio")
        assert not result.get("execution_preparation")
    assert _snapshot(tmp_path) == before
    code, released = _decision(
        tmp_path, "task-lease", "release", "--goal-id", GOAL, "--todo-id", TODO, "--owner", AGENT,
        "--expected-version", str(occupied["version"]), "--idempotency-key", occupied["idempotency_key"],
    )
    assert code == 0 and released["lease"]["status"] == "released"
    for result in (_turn(tmp_path, "released"), _quota(tmp_path)):
        assert result["selected_todo"]["todo_id"] == TODO
        assert result["execution_preparation"]["state"] == "claim_required"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_executions_are_filtered_before_backlog_cap_but_keep_bound_proof(tmp_path, monkeypatch, provider):
    busy = [_todo(), *[{**_sibling(i), "priority": "P1"} for i in range(2, 13)]]
    free = _sibling(13)
    leases = [{**_lease(), "todo_id": item["todo_id"], "idempotency_key": f"busy-{index}"}
              for index, item in enumerate(busy)]
    _run(tmp_path, monkeypatch, provider, leases, todos=[*busy, free])
    before = _snapshot(tmp_path)
    for result in (_turn(tmp_path, "at-limit"), _quota(tmp_path)):
        assert result["selected_todo"]["todo_id"] == free["todo_id"]
        assert result["execution_preparation"]["state"] == "claim_required"
    for result in (
        _turn(tmp_path, "bound", "--todo-id", TODO),
        _quota(tmp_path, "--todo-id", TODO, "--turn-instance-id", "bound-named"),
    ):
        assert result["selected_todo"]["todo_id"] == TODO
        assert result["execution_preparation"]["state"] == "ready"
        assert result["execution_preparation"]["lease_proof"]["idempotency_key"] == "busy-0"
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_history_uses_the_same_lease_snapshot(tmp_path, monkeypatch, provider):
    # Large canonical reads use a source reference, small reads a checked head.
    history = [{**_sibling(i), "done": True, "status": "done"} for i in range(2, 502)]
    free = _sibling(502)
    _run(tmp_path, monkeypatch, provider, [_lease()], todos=[_todo(), *history, free])
    before = _snapshot(tmp_path)
    for result in (_turn(tmp_path, "history"), _quota(tmp_path)):
        summary = result["agent_todo_summary"]
        assert summary["total_count"] > 500
        assert summary["open_count"] == 2
        assert result["selected_todo"]["todo_id"] == free["todo_id"]
        assert result["execution_preparation"]["state"] == "claim_required"
    assert _snapshot(tmp_path) == before
