from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from loopx.canary.runner import build_canary_smoke_suite_run
from loopx.canary.smoke_health import build_smoke_fleet_health
from loopx.cli import main as cli_main


@pytest.fixture(scope="module")
def scripts() -> tuple[str, ...]:
    preview = build_canary_smoke_suite_run(suite="full-public", execute=False)
    return tuple(check["normalized"]["script"] for check in preview["selected_checks"])


def _passing_receipt(scripts: tuple[str, ...]) -> dict[str, object]:
    return {
        "schema_version": "canary_smoke_suite_run_v0",
        "suite": "full-public",
        "timeout_seconds": 120.0,
        "failure_count": 0,
        "timeout_count": 0,
        "selected_checks": [
            {
                "normalized": {"script": script},
                "status": "passed",
                "ok": True,
                "duration_seconds": float((index % 7) + 1),
            }
            for index, script in enumerate(scripts)
        ],
    }


def test_static_health_is_compact_and_classifies_cadence() -> None:
    payload = build_smoke_fleet_health()

    assert payload["ok"] is True
    assert payload["ready"] is False
    assert payload["inventory_count"] > 0
    assert payload["cadence_counts"]["daily_full_public"] == payload["inventory_count"]
    assert payload["cadence_counts"]["pr_fast"] == 1
    assert payload["cadence_counts"]["catalog_canary"] > 0
    assert payload["cadence_counts"]["release_gate"] > 0
    assert payload["targeted_owner_count"] > 0
    assert payload["owner_gap_count"] > 0
    assert payload["workflow_contract"]["missing_scripts"] == []
    assert payload["contract_reuse"]["semantic_duplicate_inference"] == "manual_review_required"
    assert "inventory" not in payload
    assert len(json.dumps(payload, ensure_ascii=False)) < 30_000


def test_receipts_prove_complete_health_without_copying_raw_output(tmp_path: Path, scripts: tuple[str, ...]) -> None:
    receipt = _passing_receipt(scripts)
    receipt["selected_checks"][0]["stdout_tail"] = "private-looking raw output"
    receipt["selected_checks"][0]["stderr_tail"] = "/tmp/local-path"
    receipt["selected_checks"][0].update(duration_seconds=150, timeout_seconds=600)
    receipt["selected_checks"][1].update(duration_seconds=100)
    receipt_path = tmp_path / "full-public-shard.json"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    payload = build_smoke_fleet_health(receipt_paths=[receipt_path])

    assert payload["ok"] is True
    assert payload["ready"] is True
    assert payload["receipt_health"]["observed_script_count"] == len(scripts)
    assert payload["receipt_health"]["missing_script_count"] == 0
    assert payload["receipt_health"]["failure_count"] == 0
    near, = payload["receipt_health"]["near_timeout_check_examples"]
    assert near["script"] == scripts[1] and near["timeout_seconds"] == 120
    rendered = json.dumps(payload, ensure_ascii=False)
    assert "private-looking raw output" not in rendered
    assert "/tmp/local-path" not in rendered
    assert str(tmp_path) not in rendered


def test_failed_and_invalid_receipts_remain_distinct(tmp_path: Path, scripts: tuple[str, ...]) -> None:
    receipt = _passing_receipt(scripts)
    receipt["failure_count"] = 1
    receipt["selected_checks"][0].update({"status": "failed", "ok": False})
    failed_path = tmp_path / "failed.json"
    failed_path.write_text(json.dumps(receipt), encoding="utf-8")

    failed = build_smoke_fleet_health(receipt_paths=[failed_path])
    assert failed["ok"] is True
    assert failed["ready"] is False
    assert failed["receipt_health"]["failure_count"] == 1

    invalid_path = tmp_path / "invalid.json"
    invalid_path.write_text("{}", encoding="utf-8")
    invalid = build_smoke_fleet_health(receipt_paths=[invalid_path])
    assert invalid["ok"] is False
    assert invalid["ready"] is False
    assert invalid["warnings"][0]["kind"] == "unsupported_receipt"


def _run_smoke_health_cli(receipt_dir: Path) -> tuple[int, dict[str, object]]:
    # Mirrors the full-public workflow step: global --format json, then the
    # shard directory as one --receipt argument.
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            ["--format", "json", "canary", "smoke-health", "--receipt", str(receipt_dir)]
        )
    return exit_code, json.loads(output.getvalue())


@pytest.mark.parametrize("failing_shard", [False, True], ids=["all_pass", "one_failure"])
def test_cli_merges_a_shard_directory_into_the_workflow_ready_gate(
    tmp_path: Path, failing_shard: bool, scripts: tuple[str, ...]
) -> None:
    half = len(scripts) // 2
    receipt_dir = tmp_path / "smoke-results"
    receipt_dir.mkdir()
    first = _passing_receipt(scripts[:half])
    second = _passing_receipt(scripts[half:])
    if failing_shard:
        second["failure_count"] = 1
        second["selected_checks"][0].update({"status": "failed", "ok": False})
    (receipt_dir / "shard-0.json").write_text(json.dumps(first), encoding="utf-8")
    (receipt_dir / "shard-1.json").write_text(json.dumps(second), encoding="utf-8")

    exit_code, payload = _run_smoke_health_cli(receipt_dir)

    assert exit_code == 0
    receipt_health = payload["receipt_health"]
    assert receipt_health["accepted_receipt_count"] == 2
    assert receipt_health["observed_script_count"] == len(scripts)
    assert receipt_health["missing_script_count"] == 0
    assert payload["ready"] is (not failing_shard)
    assert "inventory" not in payload
    assert str(tmp_path) not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("timed_out", [False, True])
def test_cleanup_failure_blocks_readiness_without_blaming_a_passing_script(
    tmp_path: Path, timed_out: bool, scripts: tuple[str, ...]
) -> None:
    receipt = _passing_receipt(scripts)
    receipt.update(
        ok=False,
        failure_count=2 if timed_out else 1,
        cleanup_failures=[{"ok": False, "reason": "private cleanup detail"}],
    )
    if timed_out:
        receipt["timeout_count"] = 1
        receipt["selected_checks"][0].update(status="timed_out", ok=False)
    (tmp_path / "shard.json").write_text(json.dumps(receipt), encoding="utf-8")

    code, report = _run_smoke_health_cli(tmp_path)

    assert code == 0 and report["ok"] is True
    assert report["ready"] is False
    health = report["receipt_health"]
    assert health["failure_count"] == receipt["failure_count"]
    assert health["timeout_count"] == receipt["timeout_count"]
    assert [item["script"] for item in health["failure_examples"]] == ([scripts[0]] if timed_out else [])
    assert "private cleanup detail" not in json.dumps(report)


def test_cli_counts_timeouts_per_shard_without_inventing_script_failures(
    tmp_path: Path, scripts: tuple[str, ...]
) -> None:
    summary = _passing_receipt(scripts[:2])
    summary["timeout_count"] = 1
    rows = _passing_receipt(scripts[2:])
    (tmp_path / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    row_path = tmp_path / "rows.json"
    row_path.write_text(json.dumps(rows), encoding="utf-8")

    code, report = _run_smoke_health_cli(tmp_path)
    assert code == 0 and report["ready"] is False
    health = report["receipt_health"]
    assert health["timeout_count"] == health["failure_count"] == 1
    assert health["failure_examples"] == []

    # The second shard records a different timeout only in its check details.
    rows["selected_checks"][0].update(status="timed_out", ok=False)
    row_path.write_text(json.dumps(rows), encoding="utf-8")
    code, report = _run_smoke_health_cli(tmp_path)
    assert code == 0 and report["ready"] is False
    health = report["receipt_health"]
    assert health["timeout_count"] == health["failure_count"] == 2
    assert [item["script"] for item in health["failure_examples"]] == [scripts[2]]


def test_cli_rejects_invalid_counts_even_with_complete_passing_coverage(
    tmp_path: Path, scripts: tuple[str, ...]
) -> None:
    (tmp_path / "valid.json").write_text(json.dumps(_passing_receipt(scripts)), encoding="utf-8")
    for index, (field, value) in enumerate((
        ("timeout_count", 0.5), ("timeout_count", -1), ("failure_count", False),
        ("failure_count", "private detail"),
    )):
        receipt = _passing_receipt(scripts[:1])
        receipt[field] = value
        (tmp_path / f"invalid-{index}.json").write_text(json.dumps(receipt), encoding="utf-8")

    code, report = _run_smoke_health_cli(tmp_path)
    assert code == 1 and report["ok"] is False and report["ready"] is False
    assert report["receipt_health"]["accepted_receipt_count"] == 1
    assert sum(item["kind"] == "invalid_receipt" for item in report["warnings"]) == 4
    assert "private detail" not in json.dumps(report)


def test_profile_coverage_uses_discovered_names_and_refreshes_between_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.canary import runner, smoke_health, smoke_profiles

    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(runner, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(smoke_health, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(smoke_profiles, "SMOKE_SUITE_PROFILE_MANIFEST", {
        "watch": {"suite": "full-public", "modules": ["quota"], "exclude_modules": ["benchmark"]},
        "daily": {"suite": "default-public", "modules": ["quota"], "exclude_modules": ["benchmark"]},
    })
    workflow = tmp_path / smoke_health.PR_FAST_WORKFLOW
    workflow.parent.mkdir(parents=True)
    workflow.write_text("\n".join(smoke_health.PR_FAST_SCRIPTS), encoding="utf-8")
    target = examples / "plain-smoke.py"
    target.write_text("raise AssertionError('inventory must not execute')", encoding="utf-8")
    alias = examples / "quota-smoke.py"
    try:
        alias.symlink_to(target.name)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    (examples / "benchmark-quota-smoke.py").write_text("", encoding="utf-8")

    def owners() -> dict[str, set[str]]:
        report = build_smoke_fleet_health(include_inventory=True)
        return {
            row["script"]: {o for o in row["targeted_owners"] if o.startswith("smoke-profile:")}
            for row in report["inventory"]
        }

    # Selection uses the alias, but coverage belongs to the normalized script.
    quota = {"smoke-profile:daily", "smoke-profile:watch"}
    assert owners() == {"examples/plain-smoke.py": quota, "examples/benchmark-quota-smoke.py": set()}
    alias.unlink()
    alias.write_text("", encoding="utf-8")
    assert owners() == {
        "examples/plain-smoke.py": set(),
        "examples/benchmark-quota-smoke.py": set(),
        "examples/quota-smoke.py": quota,
    }
