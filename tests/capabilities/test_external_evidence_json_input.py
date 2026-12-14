from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.external_research import cli as external_cli


def _run(
    tmp_path: Path, *args: str, output_format: str | None = "json",
) -> subprocess.CompletedProcess[str]:
    format_args = [] if output_format is None else ["--format", output_format]
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--runtime-root",
         str(tmp_path / "runtime"), "--registry", str(tmp_path / "registry.json"),
         *format_args, "external-evidence", *args],
        cwd=Path(__file__).resolve().parents[2], capture_output=True,
        text=True, check=False, timeout=30,
    )


def _plan(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
    return _run(
        tmp_path, "plan", "--objective", "Inspect synthetic evidence",
        "--user-activity", "Choose a provider", "--decision", "Whether to adopt",
        "--evidence-kind", "current_behavior", "--provider-inventory-json", source,
    )


def _inventory() -> dict:
    return {"providers": [{
        "provider_id": "host:synthetic-research", "provider_kind": "method",
        "protocol": "external_evidence_research_v0", "declared": True,
        "installed": True, "enabled": True, "ready": True,
        "unavailable_reason": None,
    }]}


@pytest.mark.parametrize("action", [
    "discover", "plan", "execute", "readback", "receipt", "admit", "retire",
])
def test_source_cli_help_exposes_json_file_contract(
    tmp_path: Path, monkeypatch, action: str,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    result = _run(tmp_path, action, "--help")
    assert result.returncode == 0
    help_text = " ".join(result.stdout.split())
    assert "FILE" in help_text and "Path to" in help_text
    if action in {"discover", "plan"}:
        assert "--provider-inventory-json FILE" in help_text
        assert "providers array" in help_text and "not inline JSON" in help_text


def test_source_cli_file_read_error_is_actionable_without_echoing_input(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    for source in (
        '{"providers": [], "note": "DO_NOT_ECHO_INLINE_INPUT"}',
        str(tmp_path / "missing inventory.json"),
    ):
        result = _plan(tmp_path, source)
        payload = json.loads(result.stdout)
        assert result.returncode == 1 and payload["status"] == "invalid_request"
        assert "readable JSON file path" in payload["error"]
        assert "not inline JSON" in payload["error"]
        assert source not in result.stdout + result.stderr
        assert "Traceback" not in result.stderr


def test_source_cli_default_markdown_keeps_the_json_error_reason(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    args = ("discover", "--provider-inventory-json", str(tmp_path / "missing.json"))
    json_result = _run(tmp_path, *args)
    markdown_result = _run(tmp_path, *args, output_format=None)
    assert json_result.returncode == markdown_result.returncode == 1
    error = json.loads(json_result.stdout)
    assert error["status"] == "invalid_request"
    assert error["error"] in markdown_result.stdout
    assert "invalid_request" in markdown_result.stdout
    assert "Traceback" not in markdown_result.stderr


@pytest.mark.parametrize("content,diagnostic", [
    (b'{"providers":', "valid JSON"),
    (b'\xff\xfeinvalid', "valid JSON"),
    (b"[]", "JSON object"),
    (b'{"providers": {}}', "providers array"),
])
def test_source_cli_distinguishes_file_content_errors_and_recovers(
    tmp_path: Path, monkeypatch, content: bytes, diagnostic: str,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    path = tmp_path / "provider inventory.json"
    path.write_bytes(content)
    rejected = _plan(tmp_path, str(path))
    error = json.loads(rejected.stdout)
    assert rejected.returncode == 1 and error["status"] == "invalid_request"
    assert diagnostic in error["error"]
    assert "readable JSON file path" not in error["error"]
    assert "Traceback" not in rejected.stderr

    path.write_text(json.dumps(_inventory()), encoding="utf-8")
    recovered = _plan(tmp_path, str(path))
    plan = json.loads(recovered.stdout)
    assert recovered.returncode == 0 and plan["status"] == "ready"
    assert plan["selected_provider"]["provider_id"] == "host:synthetic-research"


def test_source_cli_preserves_valid_file_encodings_and_plan_identity(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    plans = []
    for name, encoding in (("providers with spaces.json", "utf-8"), ("{}.json", "utf-16")):
        path = tmp_path / name
        path.write_text(json.dumps(_inventory()), encoding=encoding)
        result = _plan(tmp_path, str(path))
        assert result.returncode == 0
        plans.append(json.loads(result.stdout))
    assert plans[0]["status"] == plans[1]["status"] == "ready"
    assert plans[0]["plan_id"] == plans[1]["plan_id"]


@pytest.mark.parametrize("raw_value", ["", "   "])
def test_plan_rejects_blank_provider_inventory_without_autodetect_fallback(
    tmp_path: Path, monkeypatch, raw_value: str,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    result = _plan(tmp_path, raw_value)
    payload = json.loads(result.stdout)
    assert result.returncode == 1
    assert payload["ok"] is False
    assert payload["status"] == "invalid_request"
    assert "readable JSON file path" in payload["error"]
    assert "Traceback" not in result.stderr


def test_discover_connector_registry_bare_succeeds_and_invalid_explicit_paths_fail_closed(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    bare = _run(tmp_path, "discover", "--connector-registry")
    assert bare.returncode == 0, bare.stdout + bare.stderr
    assert json.loads(bare.stdout)["status"] == "inventory_only"

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    non_object = tmp_path / "array.json"
    non_object.write_text("[]", encoding="utf-8")
    bad_connectors = tmp_path / "bad-connectors.json"
    bad_connectors.write_text(json.dumps({"connectors": {}}), encoding="utf-8")
    broken_link = tmp_path / "broken.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")

    invalid_cases = [
        ("", "readable JSON file path"),
        ("   ", "readable JSON file path"),
        (str(tmp_path / "missing.json"), "readable JSON file path"),
        (str(tmp_path), "readable JSON file path"),
        (str(broken_link), "readable JSON file path"),
        (str(corrupt), "valid JSON"),
        (str(non_object), "JSON object"),
        (str(bad_connectors), "connectors array"),
    ]
    if os.name != "nt":
        invalid_cases.append(("~loopx-missing-account/connectors.json", "readable JSON file path"))

    for raw_value, expected in invalid_cases:
        res = _run(tmp_path, "discover", "--connector-registry", raw_value)
        payload = json.loads(res.stdout)
        assert res.returncode == 1, (raw_value, res.stdout, res.stderr)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_request"
        assert expected in payload["error"]
        assert "Could not determine home directory" not in payload["error"]
        assert "Traceback" not in res.stderr


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO not supported on this platform")
def test_load_object_rejects_fifo_and_bounds_reads_before_limit(
    tmp_path: Path, monkeypatch,
) -> None:
    fifo = tmp_path / "input.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="readable JSON file path"):
        external_cli._load_object(str(fifo), label="external evidence plan")

    large = tmp_path / "large.json"
    large.write_text(" " * 64, encoding="utf-8")
    monkeypatch.setattr(external_cli, "MAX_INPUT_BYTES", 16)
    with pytest.raises(ValueError, match="16-byte limit"):
        external_cli._load_object(str(large), label="external evidence plan")


def test_readback_fails_closed_on_blank_admission_invalid_project_and_explore_flags(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    inv_path = tmp_path / "inv.json"
    inv_path.write_text(json.dumps(_inventory()), encoding="utf-8")
    planned = _plan(tmp_path, str(inv_path))
    assert planned.returncode == 0, planned.stdout + planned.stderr
    plan_obj = json.loads(planned.stdout)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan_obj), encoding="utf-8")
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_external_evidence_receipt_v0",
                "plan_id": plan_obj["plan_id"],
                "request_id": plan_obj["request"]["request_id"],
                "provider_id": plan_obj["selected_provider"]["provider_id"],
                "provider_kind": plan_obj["selected_provider"]["provider_kind"],
                "status": "succeeded",
                "sources": [
                    {
                        "source_ref": "https://example.com/spec",
                        "source_family": "public-fixture",
                        "accessed_at": "2026-12-14T00:00:00Z",
                        "publication_date": "2026-12-14",
                        "content_digest": "sha256:" + ("a" * 64),
                        "basis": "observed",
                        "finding": "Observed specification behavior.",
                    }
                ],
                "summary": "Observed one source.",
                "limitations": [],
                "completed_at": "2026-12-14T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    # Baseline valid readback succeeds without mutating missing project directory.
    valid_project = tmp_path / "uncreated-project"
    baseline = _run(
        tmp_path, "readback", "--plan-json", str(plan_path),
        "--receipt-json", str(receipt_path), "--project", str(valid_project),
    )
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    assert not valid_project.exists()

    existing_file = tmp_path / "already-a-file"
    existing_file.write_text("file", encoding="utf-8")
    broken_dir = tmp_path / "broken-project"
    broken_dir.symlink_to(tmp_path / "missing-project")

    invalid_flag_sets = [
        (["--admission-json", ""], "readable JSON file path"),
        (["--admission-json", "   "], "readable JSON file path"),
        (["--project", ""], "--project"),
        (["--project", "   "], "--project"),
        (["--project", str(existing_file)], "directory, not a file"),
        (["--project", str(existing_file / "nested")], "non-directory parent"),
        (["--project", str(broken_dir)], "broken symlink"),
        (["--project", str(broken_dir / "nested")], "broken symlink parent"),
        (["--goal-id", ""], "--goal-id"),
        (["--explore-node", "   "], "--explore-node"),
        (["--agent-id", ""], "--agent-id"),
        (["--expected-goal-id", "   "], "--expected-goal-id"),
        (["--agent-id", "agent-1"], "require both --goal-id and --explore-node"),
        (["--expected-goal-id", "goal-1"], "require both --goal-id and --explore-node"),
    ]
    if os.name != "nt":
        invalid_flag_sets.append(
            (["--project", "~loopx-missing-account/proj"], "home directory")
        )

    for extra_flags, expected in invalid_flag_sets:
        res = _run(
            tmp_path, "readback", "--plan-json", str(plan_path),
            "--receipt-json", str(receipt_path), *extra_flags,
        )
        payload = json.loads(res.stdout)
        assert res.returncode == 1, (extra_flags, res.stdout, res.stderr)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_request"
        assert expected in payload["error"]
        assert "Traceback" not in res.stderr
