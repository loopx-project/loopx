from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from loopx.cli import build_parser
from loopx.cli_commands.spend_ceiling import handle_spend_ceiling_command
from loopx.control_plane.quota.spend_observation import (
    _observed_for_rules,
    _observed_spend,
    _rule_bindings,
    _visible_run_usage,
)
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeRejected

GOAL_ID = "spend-goal"


def _usage(*, input_tokens: int = 0, output_tokens: int = 0, cost_usd: float | None = None) -> dict:
    row: dict[str, object] = {
        "schema_version": "run_usage_v0",
        "measurement_kind": "absolute",
        "source_snapshot_id": "snapshot-fixture",
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "provider": "fixture",
        "model": "fixture-model",
    }
    if cost_usd is not None:
        row["cost_usd"] = cost_usd
    return row


def _run(run_id: str, *, ago: timedelta, agent_id: str | None = None,
         usage: dict | None = None) -> dict:
    record: dict[str, object] = {
        "goal_id": GOAL_ID,
        "run_id": run_id,
        "generated_at": (datetime.now(UTC) - ago).isoformat(),
    }
    if agent_id is not None:
        record["agent_id"] = agent_id
    if usage is not None:
        record["usage"] = usage
    return record


def _runtime(tmp_path: Path, rows: list[dict], *, bad_lines: tuple[str, ...] = ()) -> Path:
    root = tmp_path / "runtime"
    runs = root / "goals" / GOAL_ID / "runs"
    runs.mkdir(parents=True)
    body = "".join(json.dumps(row) + "\n" for row in rows) + "".join(f"{line}\n" for line in bad_lines)
    (runs / "index.jsonl").write_text(body, encoding="utf-8")
    return root


def _registry(tmp_path: Path, root: Path) -> Path:
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "schema_version": "0.1",
        "common_runtime_root": str(root),
        "goals": [{"id": GOAL_ID}],
    }), encoding="utf-8")
    return path


def _configure(tmp_path: Path, root: Path, rules: list[dict]) -> dict:
    """Write the policy through the same command the operator uses."""
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    revision = int(readback["configuration_revision"])
    result: dict = readback
    for rule in rules:
        scope = ["--agent-id", rule["agent_id"]] if rule.get("agent_id") else []
        _, result = _cli(tmp_path, root, [
            "spend-ceiling", "--goal-id", GOAL_ID, *scope,
            "--unit", rule.get("unit", "tokens"),
            "--mode", rule.get("mode", "hard"),
            "--window", rule.get("window", "24h"),
            "--amount", str(rule["amount"]),
            "--owner-reference", "owner instruction",
            "--expected-revision", str(revision),
            "--execute",
        ])
        assert "configuration_revision" in result, result
        revision = int(result["configuration_revision"])
    return result


def _cli(tmp_path: Path, root: Path, argv: list[str]) -> tuple[int | None, dict]:
    args = build_parser().parse_args(["--format", "json", *argv])
    printed: list[dict] = []
    rc = handle_spend_ceiling_command(
        args,
        registry_path=_registry(tmp_path, root),
        runtime_root_arg=str(root),
        print_payload=lambda payload, *_rest: printed.append(payload),
        output_format=lambda _args: "json",
    )
    assert printed, rc
    return rc, printed[-1]


def test_goal_window_reads_the_measured_bucket(tmp_path: Path) -> None:
    rows = [
        _run("recent", ago=timedelta(hours=2), usage=_usage(input_tokens=50, output_tokens=35)),
        _run("old", ago=timedelta(days=3), usage=_usage(input_tokens=400, output_tokens=400)),
    ]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 85, "coverage": "complete"}
    assert _observed_spend(root, GOAL_ID, "tokens", "7d") == {
        "unit": "tokens", "observed": 885, "coverage": "complete"}


def test_invalid_row_and_missing_usage_are_not_zero(tmp_path: Path) -> None:
    rows = [_run("recent", ago=timedelta(hours=1), usage=_usage(input_tokens=20))]
    root = _runtime(tmp_path, rows, bad_lines=("{not json",))
    coverage = _observed_spend(root, GOAL_ID, "tokens", "24h")
    assert coverage == {"unit": "tokens", "observed": 20, "coverage": "partial"}

    bare = _runtime(tmp_path / "bare", [_run("silent", ago=timedelta(hours=1))])
    assert _observed_spend(bare, GOAL_ID, "tokens", "24h")["coverage"] == "partial"

    broken_usage = _runtime(tmp_path / "broken", [
        _run("bad", ago=timedelta(hours=1), usage={"schema_version": "run_usage_v0"}),
    ])
    assert _observed_spend(broken_usage, GOAL_ID, "tokens", "24h")["coverage"] == "partial"


def test_unpriced_window_has_no_usd_bound(tmp_path: Path) -> None:
    rows = [_run("recent", ago=timedelta(hours=1), usage=_usage(input_tokens=10))]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "usd", "24h")["coverage"] == "partial"
    priced = _runtime(tmp_path / "priced", [
        _run("recent", ago=timedelta(hours=1), usage=_usage(input_tokens=10, cost_usd=0.25)),
    ])
    assert _observed_spend(priced, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0.25, "coverage": "complete"}


def test_mixed_usage_rows_are_partial_even_when_one_run_is_measured(tmp_path: Path) -> None:
    rows = [
        _run("measured", ago=timedelta(hours=1), usage=_usage(input_tokens=20)),
        _run("silent", ago=timedelta(hours=2)),
    ]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 20, "coverage": "partial"}
    assert _observed_spend(root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0, "coverage": "partial"}


def test_mixed_prices_are_partial_even_when_one_run_is_priced(tmp_path: Path) -> None:
    rows = [
        _run("priced", ago=timedelta(hours=1), usage=_usage(input_tokens=20, cost_usd=0.25)),
        _run("unpriced", ago=timedelta(hours=2), usage=_usage(input_tokens=20)),
    ]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0.25, "coverage": "partial"}


def _void_receipt(*, ago: timedelta = timedelta(hours=1), slots: int = 1) -> dict:
    """A readable slot-void ledger receipt, not a run that carried usage."""
    receipt = _run("voided", ago=ago)
    receipt["classification"] = "quota_slot_voided"
    receipt["quota_event"] = {
        "event_type": "quota_slot_voided",
        "voided_run_generated_at": (
            datetime.now(UTC) - ago - timedelta(minutes=10)
        ).isoformat(),
        "slots": slots,
    }
    return receipt


def _spend_receipt(*, ago: timedelta = timedelta(hours=1), slots: int = 1) -> dict:
    """A readable slot-spend ledger receipt, not a run that carried usage."""
    receipt = _run("spent", ago=ago)
    receipt["classification"] = "quota_slot_spent"
    receipt["quota_event"] = {
        "event_type": "quota_slot_spent",
        "run_generated_at": receipt["generated_at"],
        "slots": slots,
    }
    return receipt


def test_slot_void_bookkeeping_rows_do_not_break_measured_coverage(tmp_path: Path) -> None:
    voided = _void_receipt()
    rows = [
        _run("measured", ago=timedelta(hours=1), usage=_usage(input_tokens=30)),
        voided,
    ]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 30, "coverage": "complete"}


def test_ledger_receipt_only_window_measures_complete_zero_spend(tmp_path: Path) -> None:
    rows = [
        _run("aged-out", ago=timedelta(days=3), usage=_usage(input_tokens=50, cost_usd=0.5)),
        _spend_receipt(ago=timedelta(hours=2)),
        _void_receipt(ago=timedelta(hours=1)),
    ]
    root = _runtime(tmp_path, rows)
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 0, "coverage": "complete"}
    assert _observed_spend(root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0, "coverage": "complete"}
    assert _observed_spend(root, GOAL_ID, "tokens", "7d") == {
        "unit": "tokens", "observed": 50, "coverage": "complete"}

    fresh = _runtime(tmp_path / "fresh", [_void_receipt(ago=timedelta(hours=1))])
    assert _observed_spend(fresh, GOAL_ID, "tokens", "7d") == {
        "unit": "tokens", "observed": 0, "coverage": "complete"}
    assert _observed_spend(fresh, GOAL_ID, "usd", "7d") == {
        "unit": "usd", "observed": 0, "coverage": "complete"}


def test_preview_and_admit_succeed_when_only_ledger_receipts_are_in_window(
    tmp_path: Path,
) -> None:
    rows = [_spend_receipt(ago=timedelta(hours=2)), _void_receipt(ago=timedelta(hours=1))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "24h", "amount": 100},
    ])

    rc, preview = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])
    assert rc == 0, preview
    assert preview["decision"]["decision"] == "admit", preview["decision"]
    assert preview["decision"]["observed"] == 0, preview["decision"]

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-receipt-only",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-2",
    ])
    assert rc == 0, admitted
    assert admitted["decision"]["decision"] == "admit", admitted["decision"]

    usd_root = _runtime(tmp_path / "usd", [_void_receipt(ago=timedelta(hours=1))])
    _configure(tmp_path / "usd", usd_root, [
        {"agent_id": None, "unit": "usd", "mode": "hard", "window": "24h", "amount": 5},
    ])
    rc, usd_preview = _cli(tmp_path / "usd", usd_root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "1", "--launch-bound-unit", "usd",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-usd",
    ])
    assert rc == 0, usd_preview
    assert usd_preview["decision"]["decision"] == "admit", usd_preview["decision"]
    assert usd_preview["decision"]["observed"] == 0, usd_preview["decision"]


def test_unreadable_or_malformed_ledger_receipt_alone_still_fails_closed(
    tmp_path: Path,
) -> None:
    unreadable = _run("broken-void", ago=timedelta(hours=1))
    unreadable["classification"] = "quota_slot_voided"
    root = _runtime(tmp_path / "unreadable", [unreadable])
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 0, "coverage": "partial"}
    assert _observed_spend(root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0, "coverage": "partial"}

    bad_timestamp = _void_receipt(ago=timedelta(hours=1))
    bad_timestamp["generated_at"] = "not-a-timestamp"
    bad_ts_root = _runtime(tmp_path / "bad-ts", [bad_timestamp])
    assert _observed_spend(bad_ts_root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 0, "coverage": "partial"}


def test_ledger_receipt_carrying_unpriced_usage_fails_closed_for_usd(tmp_path: Path) -> None:
    unpriced_receipt = _spend_receipt(ago=timedelta(hours=1))
    unpriced_receipt["usage"] = _usage(input_tokens=500, output_tokens=100)
    alone_root = _runtime(tmp_path / "alone", [unpriced_receipt])
    assert _observed_spend(alone_root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 600, "coverage": "complete"}
    assert _observed_spend(alone_root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0, "coverage": "partial"}

    mixed_root = _runtime(tmp_path / "mixed", [
        _run("priced", ago=timedelta(hours=1), usage=_usage(input_tokens=20, cost_usd=0.25)),
        unpriced_receipt,
    ])
    assert _observed_spend(mixed_root, GOAL_ID, "usd", "24h") == {
        "unit": "usd", "observed": 0.25, "coverage": "partial"}


def test_agent_scoped_ledger_receipt_only_window_is_complete_zero(tmp_path: Path) -> None:
    agent_receipt = _void_receipt(ago=timedelta(hours=1))
    agent_receipt["agent_id"] = "agent-a"
    rows = [
        agent_receipt,
        _run("other", ago=timedelta(hours=1), agent_id="agent-b",
             usage=_usage(input_tokens=45, cost_usd=0.45)),
    ]
    root = _runtime(tmp_path, rows)
    rules = [
        {"agent_id": None, "unit": "tokens", "window": "24h"},
        {"agent_id": "agent-a", "unit": "tokens", "window": "24h"},
    ]
    assert _observed_for_rules(root, GOAL_ID, rules) == {
        "": {"unit": "tokens", "observed": 45, "coverage": "complete"},
        "agent-a": {"unit": "tokens", "observed": 0, "coverage": "complete"},
    }
    assert _observed_spend(root, GOAL_ID, "usd", "24h", agent_id="agent-a") == {
        "unit": "usd", "observed": 0, "coverage": "complete"}


def test_usage_coverage_shares_observation_clock_at_window_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.quota.spend_observation as spend_observation_module

    fixed_now = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    boundary_unmeasured = {
        "goal_id": GOAL_ID,
        "run_id": "boundary-unmeasured",
        "generated_at": (fixed_now - timedelta(hours=24)).isoformat(),
    }
    recent_measured = {
        "goal_id": GOAL_ID,
        "run_id": "recent-measured",
        "generated_at": (fixed_now - timedelta(hours=1)).isoformat(),
        "usage": _usage(input_tokens=40),
    }
    root = _runtime(tmp_path, [boundary_unmeasured, recent_measured])
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "24h", "amount": 1000},
    ])

    ticks = iter([fixed_now, fixed_now + timedelta(seconds=5), fixed_now + timedelta(seconds=10)])
    monkeypatch.setattr(spend_observation_module, "now_utc", lambda: next(ticks))

    rc, preview = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-clock",
    ])
    assert rc == 0, preview
    assert preview["decision"]["decision"] == "deny", preview["decision"]
    assert preview["decision"]["reason_code"] == "spend_measurement_incomplete", preview["decision"]


def test_preview_admits_when_only_bookkeeping_rows_join_measured_history(tmp_path: Path) -> None:
    voided = _void_receipt()
    rows = [
        _run("measured", ago=timedelta(hours=1), usage=_usage(input_tokens=30)),
        voided,
    ]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "24h", "amount": 1000},
    ])

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])

    assert rc == 0, payload
    assert payload["decision"]["decision"] == "admit", payload["decision"]
    assert payload["decision"]["observed"] == 30, payload


def test_each_rule_reads_its_own_scope_and_window(tmp_path: Path) -> None:
    rows = [
        _run("goal-old", ago=timedelta(days=3), usage=_usage(input_tokens=80)),
        _run("agent-recent", ago=timedelta(hours=1), agent_id="agent-a",
             usage=_usage(input_tokens=5)),
        _run("other-recent", ago=timedelta(hours=1), agent_id="agent-b",
             usage=_usage(input_tokens=60)),
    ]
    root = _runtime(tmp_path, rows)
    rules = [
        {"agent_id": None, "unit": "tokens", "window": "7d"},
        {"agent_id": "agent-a", "unit": "tokens", "window": "24h"},
    ]
    assert _observed_for_rules(root, GOAL_ID, rules) == {
        "": {"unit": "tokens", "observed": 145, "coverage": "complete"},
        "agent-a": {"unit": "tokens", "observed": 5, "coverage": "complete"},
    }


@pytest.mark.parametrize(("owner", "bound_owner", "observed", "coverage", "reason"), [
    ("agent-a", "agent-b", 0, "partial", "spend_measurement_incomplete"),
    ("agent-b", "agent-a", 0, "partial", "spend_measurement_incomplete"),
    ("agent-a", "agent-a", 60, "complete", "spend_ceiling_exceeded"),
    ("agent-b", "agent-b", 0, "complete", "within_ceiling"),
    ("agent-b", "agent-c", 0, "complete", "within_ceiling"),
])
def test_agent_admission_checks_both_owners_without_a_pending_reservation(
    tmp_path: Path, owner: str, bound_owner: str, observed: int, coverage: str, reason: str,
) -> None:
    run = _run("measured", ago=timedelta(hours=1), agent_id=owner, usage=_usage(input_tokens=60))
    run["settlement_identity"] = {"agent_id": bound_owner}
    root = _runtime(tmp_path, [run])
    _configure(tmp_path, root, [{"amount": 1000}, {"agent_id": "agent-a", "amount": 80}])
    assert _observed_spend(root, GOAL_ID, "tokens", "24h") == {
        "unit": "tokens", "observed": 60, "coverage": "complete",
    }

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a",
        "--admit", "--request-id", "new-launch",
        "--launch-bound-amount", "30", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-new",
    ])
    assert rc == 0, payload
    decision = payload["decision"]
    assert decision["decision"] == ("admit" if reason == "within_ceiling" else "deny"), decision
    assert decision["reason_code"] == reason
    assert decision["coverage"] == coverage
    assert decision["observed"] == observed
    if decision["decision"] == "deny":
        assert payload["outstanding_reserved"] == []


@pytest.mark.parametrize(("stamp", "daily_coverage"), [
    ("2026-06-14T11:59:59Z", "complete"),
    ("2026-06-14T12:00:00Z", "partial"),
    ("unknown", "partial"),
])
def test_conflicting_ownership_only_affects_windows_that_can_contain_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stamp: str, daily_coverage: str,
) -> None:
    import loopx.control_plane.quota.spend_observation as spend_observation_module

    now = datetime(2026, 6, 15, 12, tzinfo=UTC)
    monkeypatch.setattr(spend_observation_module, "now_utc", lambda: now)
    conflict = _run("older", ago=timedelta(0), agent_id="agent-a",
                    usage=_usage(input_tokens=60, cost_usd=0.6))
    conflict["generated_at"] = stamp
    conflict["settlement_identity"] = {"agent_id": "agent-b"}
    known = _run("recent", ago=timedelta(hours=1), agent_id="agent-b",
                 usage=_usage(input_tokens=5, cost_usd=0.1))
    known["generated_at"] = (now - timedelta(hours=1)).isoformat()
    root = _runtime(tmp_path, [conflict, known])
    assert _observed_spend(root, GOAL_ID, "usd", "24h", agent_id="agent-b") == {
        "unit": "usd", "observed": 0.1, "coverage": daily_coverage,
    }
    assert _observed_spend(root, GOAL_ID, "usd", "7d", agent_id="agent-b") == {
        "unit": "usd", "observed": 0.1, "coverage": "partial",
    }


def test_preview_denies_on_the_goal_window_and_rewrites_nothing(tmp_path: Path) -> None:
    rows = [
        _run("goal-old", ago=timedelta(days=3), usage=_usage(input_tokens=80)),
        _run("agent-recent", ago=timedelta(hours=1), agent_id="agent-a",
             usage=_usage(input_tokens=5)),
    ]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "7d", "amount": 90},
        {"agent_id": "agent-a", "unit": "tokens", "mode": "hard", "window": "24h", "amount": 50},
    ])
    def snapshot() -> dict[str, bytes]:
        return {str(path.relative_to(root)): path.read_bytes()
                for path in sorted(root.rglob("*")) if path.is_file()}

    before = snapshot()

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a", "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])

    assert rc == 0, payload
    decision = payload["decision"]
    assert decision["decision"] == "deny", decision
    assert decision["reason_code"] == "spend_ceiling_exceeded", decision
    assert decision["window"] == "7d", decision
    assert snapshot() == before


def test_preview_fails_closed_on_mixed_token_history(tmp_path: Path) -> None:
    rows = [
        _run("measured", ago=timedelta(hours=1), usage=_usage(input_tokens=20)),
        _run("silent", ago=timedelta(hours=2)),
    ]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "24h", "amount": 1000},
    ])

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])

    assert rc == 0, payload
    assert payload["decision"]["decision"] == "deny", payload["decision"]
    assert payload["decision"]["reason_code"] == "spend_measurement_incomplete", payload["decision"]


def test_preview_fails_closed_on_partial_history(tmp_path: Path) -> None:
    rows = [_run("recent", ago=timedelta(hours=1), usage=_usage(input_tokens=20))]
    root = _runtime(tmp_path, rows, bad_lines=("[]",))
    _configure(tmp_path, root, [
        {"agent_id": None, "unit": "tokens", "mode": "hard", "window": "24h", "amount": 1000},
    ])

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--preview",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])

    assert rc == 0, payload
    assert payload["decision"]["reason_code"] == "spend_measurement_incomplete", payload["decision"]


@pytest.mark.parametrize("operation", ["--preview", "--admit"])
def test_foreign_usage_cannot_certify_spend_or_release_a_hold(tmp_path: Path, operation: str) -> None:
    legacy = _run("local", ago=timedelta(hours=1), usage=_usage(input_tokens=20))
    del legacy["goal_id"]
    foreign = _run("pending", ago=timedelta(hours=1), usage=_usage(input_tokens=50))
    foreign["goal_id"] = "another-goal"
    root = _runtime(tmp_path, [legacy, foreign])
    _configure(tmp_path, root, [{"amount": 100}])

    rc, payload = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, operation, "--request-id", "new-launch",
        "--launch-bound-amount", "40", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "readback-1",
    ])

    assert rc == 0, payload
    assert payload["decision"]["decision"] == "deny", payload["decision"]
    assert payload["decision"]["reason_code"] == "spend_measurement_incomplete"
    assert payload["decision"]["observed"] == 20
    assert payload["outstanding_reserved"] == []
    tracked = {"local": {"tokens"}, "pending": {"tokens"}}
    assert _visible_run_usage(root, GOAL_ID, tracked) == {"local": {"tokens": 20}}


def test_rule_bindings_pin_the_observed_policy(tmp_path: Path) -> None:
    rows = [_run("recent", ago=timedelta(hours=2), usage=_usage(input_tokens=10))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    rules = readback["contributing_rules"]
    bindings = _rule_bindings(rules)
    rule = rules[0]
    assert bindings[""] == {
        "revision": rule["revision"],
        "window": rule["window"],
        "unit": rule["unit"],
        "amount": rule["amount"],
        "mode": rule["mode"],
    }


def test_stale_rule_bindings_are_rejected_before_the_reservation_write(tmp_path: Path) -> None:
    rows = [_run("recent", ago=timedelta(hours=2), usage=_usage(input_tokens=10))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    stale = _rule_bindings(readback["contributing_rules"])
    # The operator changes the window after the observation was read.
    _configure(tmp_path, root, [{"amount": 100, "window": "7d"}])
    with pytest.raises(EffectRuntimeRejected) as caught:
        effect_runtime_result("quota.spend_ceiling.manage", {
            "runtime_root": str(root),
            "goal_id": GOAL_ID,
            "operation": "admit",
            "request_id": "stale-window",
            "observations": {"": {"unit": "tokens", "observed": 10, "coverage": "complete"}},
            "rule_bindings": stale,
            "launch_bound": {"unit": "tokens", "amount": 20, "source": "host",
                             "readback_id": "r1"},
        })
    assert "different ceiling policy" in str(caught.value)
    _, after = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert after["outstanding_reserved"] == []
    assert after["configuration_revision"] == readback["configuration_revision"] + 1


def test_settle_keeps_headroom_until_the_run_usage_is_visible(tmp_path: Path) -> None:
    rows = [_run("prior", ago=timedelta(hours=2), usage=_usage(input_tokens=20))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-lag",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    assert admitted["decision"]["headroom_before"] == 80

    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--settle", "--request-id", "req-lag",
        "--run-id", "run-lag", "--actual-amount", "50",
        "--terminal-evidence", "host run captured",
    ])
    assert rc == 0, settled
    assert settled["reservation"]["usage_visible"] is False

    rc, lagging = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, lagging
    assert lagging["decision"]["headroom_before"] == 30

    index = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    with index.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(
            _run("run-lag", ago=timedelta(0), usage=_usage(input_tokens=50))) + "\n")

    rc, caught_up = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, caught_up
    assert caught_up["decision"]["headroom_before"] == 30

    rc, follow_up = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-next",
        "--launch-bound-amount", "20", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-2",
    ])
    assert rc == 0, follow_up
    assert follow_up["decision"]["decision"] == "admit", follow_up["decision"]
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert [r["request_id"] for r in readback["outstanding_reserved"]] == ["req-next"]


def test_admission_reads_one_index_view_for_totals_and_settlements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [_run("prior", ago=timedelta(hours=2), usage=_usage(input_tokens=20))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-lag",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--settle", "--request-id", "req-lag",
        "--run-id", "run-lag", "--actual-amount", "50",
        "--terminal-evidence", "host run captured",
    ])
    assert rc == 0, settled
    assert settled["reservation"]["usage_visible"] is False

    import loopx.control_plane.quota.spend_observation as spend_observation_module

    real_loader = spend_observation_module.load_index_snapshot

    def loader_that_races(index_path: Path, **kwargs: object) -> object:
        loaded = real_loader(index_path, **kwargs)  # type: ignore[arg-type]
        # The run's usage row lands only after this view was taken. Using a
        # second read for visibility would release the hold even though the
        # total above never counted that 50.
        with index_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(
                _run("run-lag", ago=timedelta(0), usage=_usage(input_tokens=50))) + "\n")
        return loaded

    monkeypatch.setattr(spend_observation_module, "load_index_snapshot",
                        loader_that_races)
    rc, raced = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, raced
    assert raced["decision"]["headroom_before"] == 30
    monkeypatch.setattr(spend_observation_module, "load_index_snapshot", real_loader)

    # A stable view counts the run once: the hold releases and the same 50 is
    # already inside the observed total, so a further 50 still exceeds 100.
    rc, stable = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, stable
    assert stable["decision"]["headroom_before"] == 30
    rc, denied = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-next",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-2",
    ])
    assert rc == 0, denied
    assert denied["decision"]["decision"] == "deny", denied["decision"]
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert [r["request_id"] for r in readback["outstanding_reserved"]] == ["req-lag"]


def test_stale_observation_cannot_pair_with_a_released_settlement(tmp_path: Path) -> None:
    rows = [_run("prior", ago=timedelta(hours=2), usage=_usage(input_tokens=20))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    pinned = int(readback["settlement_revision"])

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-lag",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--settle", "--request-id", "req-lag",
        "--run-id", "run-lag", "--actual-amount", "50",
        "--terminal-evidence", "host run captured",
    ])
    assert rc == 0, settled
    assert settled["reservation"]["usage_visible"] is False

    index = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    with index.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(
            _run("run-lag", ago=timedelta(0), usage=_usage(input_tokens=50))) + "\n")

    # Another request sees the row, releases the settled hold and admits 10.
    rc, other = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-b",
        "--launch-bound-amount", "10", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-2",
    ])
    assert rc == 0, other
    assert other["decision"]["decision"] == "admit"
    _, released = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert released["settlement_revision"] == pinned + 1

    # The first request still holds its old observation (20). Pairing it with
    # the released store would see 80 of headroom and admit 50 past the cap.
    with pytest.raises(EffectRuntimeRejected) as caught:
        effect_runtime_result("quota.spend_ceiling.manage", {
            "runtime_root": str(root),
            "goal_id": GOAL_ID,
            "operation": "admit",
            "request_id": "req-late",
            "observations": {"": {"unit": "tokens", "observed": 20, "coverage": "complete"}},
            "expected_settlement_revision": pinned,
            "launch_bound": {"unit": "tokens", "amount": 50, "source": "host",
                             "readback_id": "rb-late"},
        })
    assert "older settlement state" in str(caught.value)
    _, after = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert [r["request_id"] for r in after["outstanding_reserved"]] == ["req-b"]

    # A re-read grades the same launch against the total that counted the 50.
    retried = effect_runtime_result("quota.spend_ceiling.manage", {
        "runtime_root": str(root),
        "goal_id": GOAL_ID,
        "operation": "admit",
        "request_id": "req-late",
        "observations": {"": {"unit": "tokens", "observed": 70, "coverage": "complete"}},
        "expected_settlement_revision": after["settlement_revision"],
        "launch_bound": {"unit": "tokens", "amount": 50, "source": "host",
                         "readback_id": "rb-late"},
    })
    assert retried["decision"]["decision"] == "deny", retried["decision"]
    _, final = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert [r["request_id"] for r in final["outstanding_reserved"]] == ["req-b"]


def test_settle_rejects_an_amount_the_run_usage_does_not_match(tmp_path: Path) -> None:
    rows = [_run("run-mismatch", ago=timedelta(hours=1), usage=_usage(input_tokens=40))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])
    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-mismatch",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--settle", "--request-id", "req-mismatch",
        "--run-id", "run-mismatch", "--actual-amount", "50",
        "--terminal-evidence", "host run captured",
    ])
    assert rc == 1, settled
    assert "does not match the run's measured usage" in settled["error"]
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert readback["outstanding_reserved"][0]["state"] == "reserved"

def test_settled_run_outside_the_rule_window_releases_its_hold(tmp_path: Path) -> None:
    rows = [_run("prior", ago=timedelta(hours=2), usage=_usage(input_tokens=10))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}])

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-old",
        "--launch-bound-amount", "50", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    assert admitted["decision"]["headroom_before"] == 90

    # The 50-token run lands only after its 24h window closed. The index holds
    # the row, but no current rule window can ever count that spend.
    index = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    with index.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_run(
            "run-old", ago=timedelta(hours=25), usage=_usage(input_tokens=50))) + "\n")

    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--settle", "--request-id", "req-old",
        "--run-id", "run-old", "--actual-amount", "50",
        "--terminal-evidence", "host run captured",
    ])
    assert rc == 0, settled
    assert settled["reservation"]["usage_visible"] is True, settled

    rc, preview = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, preview
    assert preview["decision"]["headroom_before"] == 90

    rc, follow_up = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-next",
        "--launch-bound-amount", "70", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-2",
    ])
    assert rc == 0, follow_up
    assert follow_up["decision"]["decision"] == "admit", follow_up["decision"]
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    assert [r["request_id"] for r in readback["outstanding_reserved"]] == ["req-next"]


def _reserve_for_agent_a(tmp_path: Path) -> Path:
    rows = [_run("prior", ago=timedelta(hours=2), usage=_usage(input_tokens=0))]
    root = _runtime(tmp_path, rows)
    _configure(tmp_path, root, [{"amount": 100}, {"agent_id": "agent-a", "amount": 80}])

    rc, admitted = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a",
        "--admit", "--request-id", "req-agent",
        "--launch-bound-amount", "60", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-1",
    ])
    assert rc == 0, admitted
    assert admitted["decision"]["decision"] == "admit", admitted["decision"]
    return root


@pytest.mark.parametrize(("row", "allowed"), [
    ({"agent_id": "agent-b"}, False),
    ({"agent_id": "agent-b", "usage": _usage()}, False),
    ({"agent_id": "agent-b", "usage": {"input_tokens": -1}}, False),
    ({"settlement_identity": {"agent_id": "agent-b"}}, False),
    ({"agent_id": "agent-a", "settlement_identity": {"agent_id": "agent-b"}}, False),
    ({"agent_id": "agent-a", "settlement_identity": {"agent_id": "agent-b"},
      "usage": _usage(input_tokens=60)}, False),
    ({"agent_id": "agent-a"}, True),
    ({"agent_id": "agent-a", "usage": _usage()}, True),
    (None, True),
])
def test_zero_settlement_checks_run_ownership_before_usage_arrives(
    tmp_path: Path, row: dict | None, allowed: bool,
) -> None:
    root = _reserve_for_agent_a(tmp_path)
    if row is not None:
        index = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
        with index.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**_run("run-agent", ago=timedelta(0)), **row}) + "\n")
    store = next(root.glob("goals/*/scheduler-state/*/*/*.json"))
    before = store.read_bytes()
    rc, result = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a",
        "--settle", "--request-id", "req-agent", "--run-id", "run-agent",
        "--actual-amount", "0", "--terminal-evidence", "host run captured",
    ])
    if allowed:
        assert rc == 0, result
        assert result["reservation"]["usage_visible"] is True
    else:
        assert rc == 1, result
        assert "different agent" in result["error"]
        assert store.read_bytes() == before


@pytest.mark.parametrize(("owner", "bound_owner", "release"), [
    ("agent-a", None, True),
    (None, "agent-a", True),
    (None, None, False),  # No agent aggregate can account for this row.
    ("agent-b", None, False),
    (None, "agent-b", False),
    ("agent-a", "agent-b", False),
])
def test_goal_read_respects_agent_ownership_of_settled_usage(
    tmp_path: Path, owner: str | None, bound_owner: str | None, release: bool,
) -> None:
    root = _reserve_for_agent_a(tmp_path)
    rc, settled = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a",
        "--settle", "--request-id", "req-agent", "--run-id", "run-agent",
        "--actual-amount", "60", "--terminal-evidence", "host run captured",
    ])
    assert rc == 0, settled
    assert settled["reservation"]["usage_visible"] is False

    # A Goal read sees every agent's spend. Only the matching run may replace
    # the hold, even when another agent reports the same run ID and amount.
    index = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    row = _run("run-agent", ago=timedelta(0), agent_id=owner, usage=_usage(input_tokens=60))
    if bound_owner:
        row["settlement_identity"] = {"agent_id": bound_owner, "turn_instance_id": row.pop("run_id")}
    with index.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")

    rc, preview = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID, "--preview"])
    assert rc == 0, preview
    assert preview["decision"]["observed"] == 60
    assert preview["decision"]["headroom_before"] == (40 if release else 0)

    rc, follow_up = _cli(tmp_path, root, [
        "spend-ceiling", "--goal-id", GOAL_ID, "--admit", "--request-id", "req-goal",
        "--launch-bound-amount", "5", "--launch-bound-unit", "tokens",
        "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-2",
    ])
    assert rc == 0, follow_up
    _, readback = _cli(tmp_path, root, ["spend-ceiling", "--goal-id", GOAL_ID])
    held = [r["request_id"] for r in readback["outstanding_reserved"]]
    assert follow_up["decision"]["decision"] == ("admit" if release else "deny")
    assert held == (["req-goal"] if release else ["req-agent"])
    if release:
        rc, agent = _cli(tmp_path, root, [
            "spend-ceiling", "--goal-id", GOAL_ID, "--agent-id", "agent-a", "--preview",
            "--launch-bound-amount", "30", "--launch-bound-unit", "tokens",
            "--launch-bound-source", "host", "--launch-bound-readback-id", "rb-3",
        ])
        assert rc == 0, agent
        assert agent["decision"]["decision"] == "deny"


@pytest.mark.parametrize("reverse", [False, True])
def test_ambiguous_run_usage_cannot_mix_agent_amounts_and_windows(tmp_path: Path, reverse: bool) -> None:
    from loopx.control_plane.quota.spend_observation import _visible_run_usage

    rows = [
        _run("same", ago=timedelta(hours=1), agent_id="agent-a", usage=_usage(input_tokens=20)),
        _run("same", ago=timedelta(days=2), agent_id="agent-b", usage=_usage(input_tokens=30)),
    ]
    root = _runtime(tmp_path, rows[::-1] if reverse else rows)
    assert _visible_run_usage(root, GOAL_ID, {"same": {"tokens"}}) == {
        "same": {"owner_conflict": True},
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_owner_only_row_preserves_measurement_or_marks_conflict(tmp_path: Path, reverse: bool) -> None:
    for owner, expected in [
        ("agent-a", {"agent_id": "agent-a", "tokens": 20}),
        ("agent-b", {"owner_conflict": True}),
        (None, {"writeback_agent_id": "agent-a", "tokens": 20}),
    ]:
        rows = [
            _run("r", ago=timedelta(hours=1), agent_id=owner, usage=_usage(input_tokens=20)),
            _run("r", ago=timedelta(0), agent_id="agent-a"),
        ]
        root = _runtime(tmp_path / (owner or "legacy"), rows[::-1] if reverse else rows)
        assert _visible_run_usage(root, GOAL_ID, {"r": {"tokens"}}) == {"r": expected}
