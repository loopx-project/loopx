from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy
from datetime import datetime, timezone

import pytest

import loopx.goal_portfolio as portfolio
from loopx.control_plane.runtime.run_context_retention import (
    compact_goal_semantic_history,
    goal_semantic_history_from_runs,
)
from loopx.status import compact_run
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="goal-portfolio-rt-"):
        yield

NOW = datetime(2026, 9, 10, 6, tzinfo=timezone.utc)


def registry(tmp_path, ids=("alpha", "beta", "gamma")):
    path = tmp_path / "registry.json"
    path.write_text(
        json.dumps(
            {
                "goals": [
                    {"id": i, "coordination": {"registered_agents": ["worker"]}}
                    for i in ids
                ]
            }
        )
    )
    return path


def status(goal_id, *, stamp="2026-09-10T05:00:00Z"):
    delivery = {
        "goal_id": goal_id,
        "agent_id": "worker",
        "todo_id": "todo-delivery",
        "generated_at": stamp,
        "delivery_outcome": "outcome_progress",
        "progress_observation": {
            "schema_version": "typed_progress_observation_v0",
            "result_class": "advanced",
            "work_item_id": "todo-delivery",
            "evidence_ids": ["private-source-body-is-not-for-export"],
        },
    }
    runs = [
        {
            "goal_id": goal_id,
            "agent_id": "worker",
            "generated_at": stamp,
            "classification": "quota_slot_spent",
        }
        for _ in range(1000)
    ] + [delivery]
    history = compact_goal_semantic_history(
        goal_semantic_history_from_runs(runs), compact_run=compact_run
    )
    return {
        "ok": True,
        "run_history": {
            "goals": [
                {
                    "id": goal_id,
                    "latest_status_run": delivery,
                    "latest_runs": runs[:2],
                    "semantic_history": history,
                }
            ]
        },
    }


@pytest.fixture
def reads(monkeypatch):
    calls = []

    def read(**kwargs):
        selected = kwargs.get("goal_id")
        calls.append(selected)
        if selected is None:
            ids = [
                g["id"]
                for g in json.loads(kwargs["registry_path"].read_text())["goals"]
            ]
            return {
                "ok": True,
                "run_history": {
                    "goals": [status(g)["run_history"]["goals"][0] for g in ids]
                },
            }
        return status(selected)

    monkeypatch.setattr(portfolio, "collect_status", read)
    monkeypatch.setattr(
        portfolio,
        "build_quota_should_run",
        lambda *a, **k: {
            "ok": True,
            "agent_identity": {"agent_id": "worker"},
            "waiting_on": "codex",
            "normal_delivery_allowed": True,
            "selected_todo": {
                "todo_id": "todo-run",
                "goal_id": k["goal_id"],
                "status": "open",
                "role": "agent",
            },
        },
    )
    return calls


def test_inventory_scope_and_limits_are_not_an_attention_queue(tmp_path, reads):
    path = registry(tmp_path)
    before = path.read_bytes()
    result = portfolio.build_goal_portfolio(registry_path=path, limit=1, now=NOW)
    assert reads == ["alpha"]
    assert result["coverage"]["discovered"] == 3
    assert result["coverage"]["verified"] == 1
    assert result["coverage"]["omitted"] == 2
    assert not result["coverage"]["complete"]
    assert path.read_bytes() == before
    reads.clear()
    scoped = portfolio.build_goal_portfolio(
        registry_path=path, goal_ids=["beta"], now=NOW
    )
    assert reads == ["beta"]
    assert scoped["coverage"]["complete"]
    assert "private-source-body" not in json.dumps(scoped)
    assert scoped["goals"][0]["host_id"] is None


def test_portfolio_rows_project_exact_goal_instance_identity_only_when_requested(
    tmp_path, reads
):
    path = registry(tmp_path, ("alpha",))
    payload = json.loads(path.read_text())
    payload["goals"][0]["goal_instance_id"] = "ginst_" + "a" * 32
    path.write_text(json.dumps(payload))

    default = portfolio.build_goal_portfolio(registry_path=path, now=NOW)
    result = portfolio.build_goal_portfolio(
        registry_path=path,
        now=NOW,
        include_goal_instance_id=True,
    )

    assert "goal_instance_id" not in default["goals"][0]
    assert result["goals"][0]["goal_id"] == "alpha"
    assert result["goals"][0]["goal_instance_id"] == "ginst_" + "a" * 32


def test_quota_noise_does_not_evict_recorded_delivery(tmp_path, reads):
    result = portfolio.build_goal_portfolio(
        registry_path=registry(tmp_path, ("alpha",)), now=NOW
    )
    row = result["goals"][0]
    assert row["deliveries"][0]["todo_id"] == "todo-delivery"
    assert row["deliveries"][0]["evidence_refs"]
    assert row["deliveries"][0]["verification"] == "core_recorded_evidence_refs"
    assert row["agents"][0]["todos"][0]["readiness"] == "runnable"


LIFECYCLE_FIXTURE = {
    "schema_version": "goal_artifact_lifecycle_projection_v0",
    "goal_id": "alpha",
    "lifecycle_phase": "qualifying",
    "milestones": [
        {
            "id": "outcome_progress",
            "label": "advance the Goal",
            "reached": True,
            "reached_evidence_refs": ["sha256:fixture"],
            "source": "evidence",
        }
    ],
    "guards": [],
    "next_transitions": [],
}


def lifecycle_reader(projection: dict | None):
    """A collector stand-in that attaches, or withholds, the lifecycle key.

    It answers the shared all-Goals read too, because a two-Goal portfolio
    inside the collection limit is collected once.
    """

    def record(goal_id):
        entry = status(goal_id)["run_history"]["goals"][0]
        if projection is not None:
            entry["artifact_lifecycle"] = {**deepcopy(projection), "goal_id": goal_id}
        return entry

    def read(**kwargs):
        selected = kwargs.get("goal_id")
        ids = [selected] if selected else [
            g["id"] for g in json.loads(kwargs["registry_path"].read_text())["goals"]
        ]
        return {"ok": True, "run_history": {"goals": [record(i) for i in ids]}}

    return read


def test_lifecycle_readback_is_opt_in_and_never_a_silent_gap(
    tmp_path, reads, monkeypatch
):
    """The manager cannot read a missing projection as "no milestones".

    Default callers stay byte-for-byte unaffected; a caller that asks for the
    lifecycle either receives the collector's own projection or a typed gap
    naming why, including for a Goal this reader excluded before any read.
    """

    path = registry(tmp_path, ("alpha", "beta"))
    monkeypatch.setattr(
        portfolio, "collect_status", lifecycle_reader(LIFECYCLE_FIXTURE)
    )
    default = portfolio.build_goal_portfolio(registry_path=path, now=NOW)
    assert all("goal_lifecycle" not in row for row in default["goals"]), default
    assert "Goal lifecycle readback" not in json.dumps(default)

    requested = portfolio.build_goal_portfolio(
        registry_path=path, now=NOW, include_goal_lifecycle=True
    )
    assert requested["goals"][0]["goal_lifecycle"] == {
        **LIFECYCLE_FIXTURE,
        "goal_id": "alpha",
    }
    assert "Goal lifecycle readback" in requested["limitations"][-1]
    assert "goal_lifecycle" not in default["limitations"][-1]


def test_lifecycle_readback_names_every_unavailable_reason(
    tmp_path, reads, monkeypatch
):
    path = registry(tmp_path, ("alpha", "beta"))
    monkeypatch.setattr(portfolio, "collect_status", lifecycle_reader(None))
    derived_absent = portfolio.build_goal_portfolio(
        registry_path=path, now=NOW, include_goal_lifecycle=True
    )
    reasons = {
        row["goal_lifecycle"]["reason"] for row in derived_absent["goals"]
    }
    assert reasons == {"projection_not_derived"}
    assert all(
        row["goal_lifecycle"]["schema_version"]
        == portfolio.GOAL_LIFECYCLE_READBACK_SCHEMA_VERSION
        and row["goal_lifecycle"]["status"] == "unavailable"
        for row in derived_absent["goals"]
    )

    limited = portfolio.build_goal_portfolio(
        registry_path=path, limit=1, now=NOW, include_goal_lifecycle=True
    )
    assert [row["goal_lifecycle"]["reason"] for row in limited["goals"]] == [
        "projection_not_derived",
        "goal_not_read",
    ]

    attach = lifecycle_reader(LIFECYCLE_FIXTURE)

    def changed_read(**kwargs):
        path.write_text(path.read_text() + "\n")
        return attach(**kwargs)

    monkeypatch.setattr(portfolio, "collect_status", changed_read)
    changed = portfolio.build_goal_portfolio(
        registry_path=path, now=NOW, include_goal_lifecycle=True
    )
    assert [row["goal_lifecycle"]["reason"] for row in changed["goals"]] == [
        "inventory_changed_during_collection"
    ] * 2
    # A projection derived from a source that changed mid-read must not survive
    # as a phase the manager would report as current.
    assert "lifecycle_phase" not in json.dumps(changed)

    monkeypatch.setattr(
        portfolio, "collect_status", lifecycle_reader(LIFECYCLE_FIXTURE)
    )
    for bad in (1, "yes", None):
        with pytest.raises(ValueError):
            portfolio.build_goal_portfolio(
                registry_path=path, now=NOW, include_goal_lifecycle=bad
            )


@pytest.mark.parametrize(
    "mode,quality",
    [
        ("stale", "stale"),
        ("future", "conflicting"),
        ("unreadable", "unreadable"),
        ("changed", "conflicting"),
    ],
)
def test_bad_sources_never_claim_no_progress(
    tmp_path, reads, monkeypatch, mode, quality
):
    path = registry(tmp_path, ("alpha",))

    def read(**kwargs):
        if mode == "unreadable":
            raise OSError("private credential-bearing path")
        if mode == "changed":
            path.write_text(path.read_text() + "\n")
        stamp = (
            "2020-01-01T00:00:00Z"
            if mode == "stale"
            else "2030-01-01T00:00:00Z"
            if mode == "future"
            else "2026-09-10T05:00:00Z"
        )
        return status(kwargs["goal_id"], stamp=stamp)

    monkeypatch.setattr(portfolio, "collect_status", read)
    result = portfolio.build_goal_portfolio(registry_path=path, now=NOW)
    assert result["goals"][0]["quality"] == quality
    assert result["goals"][0]["progress"] == "unknown"
    assert not result["coverage"]["complete"]
    assert "credential-bearing" not in json.dumps(result)


def test_empty_missing_duplicate_and_malformed_inventory_are_not_healthy(
    tmp_path, reads
):
    empty = portfolio.build_goal_portfolio(
        registry_path=registry(tmp_path, ()), now=NOW
    )
    assert not empty["coverage"]["complete"]
    assert "empty_inventory" in empty["warnings"]
    result = portfolio.build_goal_portfolio(
        registry_path=registry(tmp_path, ("alpha", "alpha")),
        goal_ids=["alpha", "missing"],
        now=NOW,
    )
    assert result["coverage"]["conflicting"] == 1
    assert result["scope"]["missing_goal_ids"] == ["missing"]
    assert reads == []
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert (
        portfolio.build_goal_portfolio(registry_path=bad)["coverage"]["discovered"]
        is None
    )


def test_evidence_slot_skips_unsubstantiated_and_gap_rows():
    base = status("alpha")["run_history"]["goals"][0]["latest_status_run"]
    wrong = deepcopy(base)
    wrong["progress_observation"]["work_item_id"] = "another-todo"
    gap = {**base, "delivery_outcome": "outcome_gap"}
    value = compact_goal_semantic_history(
        goal_semantic_history_from_runs([wrong, gap, base]), compact_run=compact_run
    )
    retained = value["agents"][0]["latest_evidence_delivery_run"]
    assert retained["todo_id"] == retained["progress_observation"]["work_item_id"]
    assert retained["delivery_outcome"] == "outcome_progress"


def test_safe_input_bounds(tmp_path):
    path = registry(tmp_path)
    for kwargs in (
        {"goal_ids": ["../outside"]},
        {"limit": 0},
        {"max_age_hours": float("nan")},
    ):
        with pytest.raises(ValueError):
            portfolio.build_goal_portfolio(registry_path=path, **kwargs)


def test_shipped_cli_reports_empty_coverage_without_writing_registry(tmp_path):
    path = registry(tmp_path, ())
    before = path.read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(path),
            "--runtime-root",
            str(tmp_path / "runtime"),
            "--format",
            "json",
            "goal-portfolio",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["coverage"]["discovered"] == 0
    assert payload["coverage"]["complete"] is False
    assert path.read_bytes() == before


def test_stale_projection_and_partial_agent_coverage_remain_visible(
    tmp_path, reads, monkeypatch
):
    path = registry(tmp_path, ("alpha",))
    data = json.loads(path.read_text())
    data["goals"][0]["coordination"]["registered_agents"] = [
        f"worker-{i}" for i in range(10)
    ]
    path.write_text(json.dumps(data))
    monkeypatch.setattr(
        portfolio,
        "build_quota_should_run",
        lambda *a, **k: {
            "ok": True,
            "agent_identity": {"agent_id": k["agent_id"]},
            "stale_latest_run_warning": {"requires_refresh_state": True},
        },
    )
    result = portfolio.build_goal_portfolio(registry_path=path, now=NOW)
    row = result["goals"][0]
    assert row["quality"] == "stale"
    assert row["agent_coverage"] == {"discovered": 10, "attempted": 8, "omitted": 2}
    assert "agent_coverage_incomplete" in row["warnings"]
    assert "latest_run_projection_stale" in row["warnings"]
    assert not result["coverage"]["complete"]


def test_source_file_change_is_detected_without_registry_change(
    tmp_path, reads, monkeypatch
):
    path = registry(tmp_path, ("alpha",))
    state = tmp_path / "state.md"
    state.write_text("before")
    data = json.loads(path.read_text())
    data["goals"][0].update(repo=str(tmp_path), state_file="state.md")
    path.write_text(json.dumps(data))
    before_registry = path.read_bytes()

    def read(**kwargs):
        state.write_text("changed during collection")
        return status(kwargs["goal_id"])

    monkeypatch.setattr(portfolio, "collect_status", read)
    result = portfolio.build_goal_portfolio(registry_path=path, now=NOW)
    assert path.read_bytes() == before_registry
    assert result["goals"][0]["quality"] == "conflicting"
    assert "source_changed_during_collection" in result["goals"][0]["warnings"]


def test_mismatched_delivery_identity_is_not_accepted(tmp_path, reads, monkeypatch):
    def read(**kwargs):
        payload = status(kwargs["goal_id"])
        payload["run_history"]["goals"][0]["semantic_history"]["agents"][0][
            "latest_evidence_delivery_run"
        ]["goal_id"] = "another-goal"
        return payload

    monkeypatch.setattr(portfolio, "collect_status", read)
    result = portfolio.build_goal_portfolio(
        registry_path=registry(tmp_path, ("alpha",)), now=NOW
    )
    assert result["goals"][0]["quality"] == "conflicting"
    assert result["goals"][0]["deliveries"] == []


def test_full_inventory_reuses_one_authoritative_collection(tmp_path, reads):
    ids = tuple(f"goal-{i:02}" for i in range(45))
    result = portfolio.build_goal_portfolio(registry_path=registry(tmp_path, ids), limit=128, now=NOW)
    assert reads == [None]
    assert result['coverage']['discovered'] == 45
    assert result['coverage']['verified'] == 45
    assert result['coverage']['omitted'] == 0
    assert {g['goal_id'] for g in result['goals']} == set(ids)


def test_stopped_goals_skip_core_reads_without_hiding_stale_active(monkeypatch, tmp_path):
    path = registry(tmp_path, ('a-stopped', 'b-stale', 'c-active'))
    data = json.loads(path.read_text())
    data['goals'][0]['activation'] = {'state': 'stopped'}
    path.write_text(json.dumps(data))
    calls, reads = [], []
    monkeypatch.setattr(portfolio, 'collect_status', lambda **kw: calls.append(kw) or {})
    def read(goal, **kwargs):
        reads.append(goal['id'])
        return {'goal_id': goal['id'], 'quality': 'stale', 'progress': 'unknown', 'warnings': [], 'source': {}}
    monkeypatch.setattr(portfolio, '_read_goal', read)
    result = portfolio.build_goal_portfolio(registry_path=path, include_stopped=False)
    assert reads == ['b-stale', 'c-active']
    assert calls[0]['activation_state_filter'] == 'active'
    assert result['coverage']['stopped_excluded'] == 1
    assert result['coverage']['attempted'] == 2
    assert result['goals'][0]['activation_state'] == 'stopped'
    assert result['goals'][1]['quality'] == 'stale'
    reads.clear()
    # Stopped entries do not consume the active read limit.
    portfolio.build_goal_portfolio(registry_path=path, include_stopped=False, limit=1)
    assert reads == ['b-stale']
    reads.clear()
    portfolio.build_goal_portfolio(registry_path=path, include_stopped=True)
    assert 'a-stopped' in reads


def test_activation_change_during_collection_is_not_silently_hidden(monkeypatch, tmp_path):
    path = registry(tmp_path, ('alpha', 'beta'))
    data = json.loads(path.read_text())
    data['goals'][0]['activation'] = {'state': 'stopped'}
    path.write_text(json.dumps(data))
    def read(goal, **kwargs):
        data['goals'][0]['activation']['state'] = 'active'
        path.write_text(json.dumps(data))
        return {'goal_id': goal['id'], 'quality': 'stale', 'progress': 'unknown', 'warnings': []}
    monkeypatch.setattr(portfolio, '_read_goal', read)
    result = portfolio.build_goal_portfolio(registry_path=path, include_stopped=False)
    assert result['coverage']['stopped_excluded'] == 0
    assert result['goals'][0]['activation_state'] == 'unknown'
    assert result['goals'][0]['quality'] == 'conflicting'


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_portfolio_resolves_code_once_per_read_and_keeps_registration_live(
    tmp_path, monkeypatch, provider,
):
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )
    from loopx.control_plane import effect_runtime

    path, _, state = promoted_create_fixture(
        tmp_path, provider=provider, registered_agents=["agent-a", "agent-b"],
    )
    source = json.loads(path.read_text())
    source["goals"][0].update(domain="portfolio", adapter={"kind": "generic_project_goal_v0"})
    path.write_text(json.dumps(source))
    state_before = state.read_bytes()
    fingerprints = []
    fingerprint = effect_runtime._runtime_fingerprint

    def observe_code_read():
        revision = fingerprint()
        fingerprints.append(revision)
        return revision

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", observe_code_read)
    first = portfolio.build_goal_portfolio(registry_path=path)
    assert len(fingerprints) == 1, f"resolved code {len(fingerprints)} times"
    assert [a["agent_id"] for a in first["goals"][0]["agents"]] == ["agent-a", "agent-b"]
    source["goals"][0]["coordination"]["registered_agents"] = ["agent-b"]
    path.write_text(json.dumps(source))
    second = portfolio.build_goal_portfolio(registry_path=path)
    assert len(fingerprints) == 2
    assert [a["agent_id"] for a in second["goals"][0]["agents"]] == ["agent-b"]
    assert second["inventory_revision"] != first["inventory_revision"]
    assert second["goals"][0]["progress"] == "unknown"
    assert state.read_bytes() == state_before


def _batch_status_with_contract(
    ids: tuple[str, ...],
    *,
    diagnostics: list[dict[str, object]],
    global_registry: dict[str, object] | None = None,
    contract_overrides: dict[str, object] | None = None,
    status_overrides: dict[str, object] | None = None,
) -> dict[str, object]:
    from loopx.control_plane.goals.contract_health import contract_error_views

    views = contract_error_views(
        [item for item in diagnostics if isinstance(item, dict)]
    )
    contract: dict[str, object] = {
        "ok": False,
        "summary": {"errors": len(views["errors"]), "warnings": 0, "checks": 1},
        "errors": list(views["errors"]),
        "error_diagnostics": list(diagnostics),
        "global_errors": list(views["global_errors"]),
        "goal_errors": dict(views["goal_errors"]),
    }
    if contract_overrides:
        contract.update(contract_overrides)
    payload: dict[str, object] = {
        "ok": False,
        "global_registry": {"ok": True} if global_registry is None else global_registry,
        "contract": contract,
        "contract_summary": dict(contract["summary"])
        if isinstance(contract.get("summary"), dict)
        else contract.get("summary"),
        "contract_errors": list(views["errors"])[:3],
        "contract_errors_total_count": len(views["errors"]),
        "contract_errors_truncated": len(views["errors"]) > 3,
        "run_history": {
            "goals": [status(goal_id)["run_history"]["goals"][0] for goal_id in ids]
        },
    }
    if status_overrides:
        payload.update(status_overrides)
    return payload


def test_batch_scoped_contract_failure_preserves_healthy_sibling_goals(
    tmp_path, reads, monkeypatch
):
    from loopx.control_plane.goals.contract_health import contract_error_diagnostic

    ids = ("alpha", "beta", "gamma")
    path = registry(tmp_path, ids)
    diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="beta: canonical Todo contract unavailable",
        goal_id="beta",
    )
    batch = _batch_status_with_contract(ids, diagnostics=[diag])
    calls: list[str | None] = []
    monkeypatch.setattr(
        portfolio,
        "collect_status",
        lambda **kw: calls.append(kw.get("goal_id")) or deepcopy(batch),
    )

    result = portfolio.build_goal_portfolio(registry_path=path, limit=10, now=NOW)
    assert calls == [None]
    by_id = {row["goal_id"]: row for row in result["goals"]}
    assert by_id["alpha"]["quality"] == "verified"
    assert by_id["alpha"]["progress"] == "recorded_delivery_available"
    assert "core_status_health_unverified" not in by_id["alpha"]["warnings"]
    assert by_id["gamma"]["quality"] == "verified"
    assert by_id["gamma"]["progress"] == "recorded_delivery_available"
    assert by_id["beta"]["quality"] == "unreadable"
    assert by_id["beta"]["progress"] == "unknown"
    assert "core_status_health_unverified" in by_id["beta"]["warnings"]
    assert result["coverage"]["verified"] == 2
    assert result["coverage"]["unreadable"] == 1
    assert result["coverage"]["complete"] is False


def test_batch_scoped_multi_goal_contract_failure_and_state_file_missing(
    tmp_path, reads, monkeypatch
):
    from loopx.control_plane.goals.contract_health import contract_error_diagnostic

    ids = ("alpha", "beta", "gamma", "delta")
    path = registry(tmp_path, ids)
    diag = contract_error_diagnostic(
        code="registry_conflict",
        message="beta, gamma: shared state conflict",
        goal_ids=["beta", "gamma"],
    )
    batch = _batch_status_with_contract(
        ids,
        diagnostics=[diag],
        global_registry={
            "ok": True,
            "findings": [{"kind": "state_file_missing", "goal_id": "delta"}],
        },
    )
    monkeypatch.setattr(portfolio, "collect_status", lambda **kw: deepcopy(batch))

    result = portfolio.build_goal_portfolio(registry_path=path, limit=10, now=NOW)
    by_id = {row["goal_id"]: row for row in result["goals"]}
    assert by_id["alpha"]["quality"] == "verified"
    assert by_id["alpha"]["progress"] == "recorded_delivery_available"
    for failed_id in ("beta", "gamma", "delta"):
        assert by_id[failed_id]["quality"] == "unreadable", by_id[failed_id]
        assert by_id[failed_id]["progress"] == "unknown"
        assert "core_status_health_unverified" in by_id[failed_id]["warnings"]
    assert result["coverage"]["verified"] == 1
    assert result["coverage"]["unreadable"] == 3
    assert result["coverage"]["complete"] is False


@pytest.mark.parametrize(
    "tamper",
    [
        "global_diagnostic",
        "unregistered_goal",
        "unregistered_goals_member",
        "empty_diagnostics",
        "malformed_schema",
        "unknown_scope",
        "extra_raw_error",
        "extra_top_level_contract_error",
        "summary_error_count_mismatch",
        "unhealthy_global_registry",
        "contract_ok_true_despite_status_false",
    ],
)
def test_batch_contract_failure_fails_closed_on_global_or_untrusted_payloads(
    tmp_path, reads, monkeypatch, tamper
):
    from loopx.control_plane.goals.contract_health import contract_error_diagnostic

    ids = ("alpha", "beta")
    path = registry(tmp_path, ids)
    base_diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="beta: canonical Todo contract unavailable",
        goal_id="beta",
    )
    diagnostics: list[dict[str, object]] = [base_diag]
    global_registry: dict[str, object] = {"ok": True}
    contract_overrides: dict[str, object] = {}
    status_overrides: dict[str, object] = {}

    if tamper == "global_diagnostic":
        diagnostics.append(
            contract_error_diagnostic(
                code="registry_corrupt",
                message="registry unreadable",
            )
        )
    elif tamper == "unregistered_goal":
        diagnostics = [
            contract_error_diagnostic(
                code="canonical_authority_required",
                message="ghost-goal: canonical Todo contract unavailable",
                goal_id="ghost-goal",
            )
        ]
    elif tamper == "unregistered_goals_member":
        diagnostics = [
            contract_error_diagnostic(
                code="registry_conflict",
                message="beta, ghost-goal: conflict",
                goal_ids=["beta", "ghost-goal"],
            )
        ]
    elif tamper == "empty_diagnostics":
        diagnostics = []
        contract_overrides = {"errors": ["beta: untyped failure"], "summary": {"errors": 1}}
    elif tamper == "malformed_schema":
        diagnostics = [{**base_diag, "schema_version": "unexpected_v9"}]
    elif tamper == "unknown_scope":
        diagnostics = [{**base_diag, "scope": "workspace"}]
    elif tamper == "extra_raw_error":
        contract_overrides = {
            "errors": [base_diag["message"], "untyped global error"],
        }
    elif tamper == "extra_top_level_contract_error":
        status_overrides = {"contract_errors": ["tampered top-level error"]}
    elif tamper == "summary_error_count_mismatch":
        contract_overrides = {"summary": {"errors": 2, "warnings": 0, "checks": 1}}
    elif tamper == "unhealthy_global_registry":
        global_registry = {"ok": False}
    elif tamper == "contract_ok_true_despite_status_false":
        contract_overrides = {"ok": True}

    batch = _batch_status_with_contract(
        ids,
        diagnostics=diagnostics,
        global_registry=global_registry,
        contract_overrides=contract_overrides,
        status_overrides=status_overrides,
    )
    monkeypatch.setattr(portfolio, "collect_status", lambda **kw: deepcopy(batch))

    result = portfolio.build_goal_portfolio(registry_path=path, limit=10, now=NOW)
    for row in result["goals"]:
        assert row["quality"] == "unreadable", (tamper, row)
        assert row["progress"] == "unknown", (tamper, row)
        assert "core_status_health_unverified" in row["warnings"], (tamper, row)
    assert result["coverage"]["verified"] == 0
    assert result["coverage"]["unreadable"] == 2
    assert result["coverage"]["complete"] is False


def test_single_goal_read_never_bypasses_unhealthy_status(
    tmp_path, reads, monkeypatch
):
    from loopx.control_plane.goals.contract_health import contract_error_diagnostic

    ids = ("alpha", "beta")
    path = registry(tmp_path, ids)
    diag = contract_error_diagnostic(
        code="canonical_authority_required",
        message="beta: canonical Todo contract unavailable",
        goal_id="beta",
    )
    unhealthy = _batch_status_with_contract(ids, diagnostics=[diag])
    monkeypatch.setattr(portfolio, "collect_status", lambda **kw: deepcopy(unhealthy))

    result = portfolio.build_goal_portfolio(
        registry_path=path, goal_ids=["alpha"], now=NOW
    )
    assert result["goals"][0]["quality"] == "unreadable"
    assert "core_status_health_unverified" in result["goals"][0]["warnings"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_shipped_cli_goal_portfolio_isolates_unmigrated_goal_in_mixed_registry(
    tmp_path, monkeypatch, provider
):
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    registry_path = runtime / "registry.global.json"
    goals = []
    state_by_goal = {}
    for goal_id in ("healthy", "unmigrated"):
        project = tmp_path / goal_id
        project.mkdir()
        state = project / "ACTIVE_GOAL_STATE.md"
        state.write_text(
            "---\nstatus: active\nowner_mode: goal\n---\n\n"
            "## Agent Todo\n\n- [ ] Verify the registered work.\n"
            f"  <!-- loopx:todo todo_id=todo_{goal_id} role=agent "
            "task_class=advancement_task status=open -->\n"
        )
        goals.append(
            {
                "id": goal_id,
                "repo": str(project),
                "state_file": state.name,
                "status": "active",
                "domain": "software",
                "adapter": {
                    "kind": "read_only_project_map_v0",
                    "status": "connected-read-only",
                },
                "coordination": {"registered_agents": ["worker"]},
            }
        )
        state_by_goal[goal_id] = state
    initialize_canonical_source_fixture(
        runtime,
        "healthy",
        state_path=state_by_goal["healthy"],
        provider=provider,
    )
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "registry_role": "global-local",
                "common_runtime_root": str(runtime),
                "goals": goals,
            },
            indent=2,
        )
    )
    before_registry = registry_path.read_bytes()
    before_unmigrated = state_by_goal["unmigrated"].read_bytes()

    batch_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "goal-portfolio",
            "--limit",
            "10",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert batch_proc.returncode == 0, batch_proc.stderr
    batch_payload = json.loads(batch_proc.stdout)

    single_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "goal-portfolio",
            "--goal-id",
            "healthy",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert single_proc.returncode == 0, single_proc.stderr
    single_payload = json.loads(single_proc.stdout)

    by_id = {row["goal_id"]: row for row in batch_payload["goals"]}
    single_healthy = single_payload["goals"][0]
    assert by_id["unmigrated"]["quality"] == "unreadable"
    assert "core_status_health_unverified" in by_id["unmigrated"]["warnings"]
    assert by_id["healthy"]["quality"] == single_healthy["quality"]
    assert by_id["healthy"]["quality"] != "unreadable"
    assert "core_status_health_unverified" not in by_id["healthy"]["warnings"]
    assert [a["agent_id"] for a in by_id["healthy"]["agents"]] == ["worker"]
    assert by_id["healthy"]["agents"][0]["source_verified"] is True
    assert batch_payload["coverage"]["unreadable"] == 1
    assert batch_payload["coverage"]["complete"] is False
    assert registry_path.read_bytes() == before_registry
    assert state_by_goal["unmigrated"].read_bytes() == before_unmigrated
