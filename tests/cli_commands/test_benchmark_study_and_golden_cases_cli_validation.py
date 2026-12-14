"""Regression tests for fail-closed CLI and store validation in benchmark golden-cases and study commands."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys

import pytest

from loopx.capabilities.benchmark_toolkit import (
    build_benchmark_upload_envelope,
    read_benchmark_local_upload_records,
    read_benchmark_upload_receipt,
    simulate_benchmark_upload,
    study_projection,
)
from loopx.cli import main
from loopx.cli_commands import benchmark_golden_cases, benchmark_study


def _minimal_study_manifest(study_id: str = "study-val") -> dict[str, object]:
    return {
        "schema_version": "benchmark_study_manifest_v0",
        "benchmark_id": "bench-val",
        "study_id": study_id,
        "protocol_id": "solver-v1",
        "comparison_protocol_id": "comparison-v1",
        "case_set": {
            "case_set_id": "public-cases-v1",
            "case_ids": ["case-1"],
        },
        "factors": [{"factor_id": "orchestrator", "levels": ["goal", "loopx"]}],
        "arms": [
            {
                "arm_id": "goal_plain",
                "arm_role": "baseline",
                "factor_assignments": {"orchestrator": "goal"},
            },
            {
                "arm_id": "loopx_plain",
                "arm_role": "treatment",
                "factor_assignments": {"orchestrator": "loopx"},
            },
        ],
        "baseline_arm_id": "goal_plain",
        "metrics": [
            {
                "metric_name": "score",
                "role": "primary",
                "unit": "pts",
                "higher_is_better": True,
                "binary": False,
            }
        ],
        "source_revisions": [{"component": "runner", "revision": "0123456789abcdef"}],
        "labels": {"title": "Validation study"},
        "extension_metadata": {},
        "privacy_classification": "public_safe",
    }


def _minimal_upload_envelope(
    *, study_id: str = "study-val", idempotency_key: str = "key-1"
) -> dict[str, object]:
    return build_benchmark_upload_envelope(
        _minimal_study_manifest(study_id=study_id),
        record_kind="study_manifest",
        producer_id="loopx-cli",
        producer_version="2.4.3",
        benchmark_id="bench-val",
        study_id=study_id,
        idempotency_key=idempotency_key,
        observed_at="2026-12-14T12:00:00Z",
        source_revision="a" * 40,
    )


def _minimal_golden_catalog() -> dict[str, object]:
    seed_path = (
        Path(__file__).resolve().parents[2]
        / "benchmark"
        / "golden-cases"
        / "catalog.v0.json"
    )
    loaded = json.loads(seed_path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_golden_cases_read_helpers_and_cli_validation(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        benchmark_golden_cases._read_json("", "--catalog-json")
    with pytest.raises(ValueError, match="regular file"):
        benchmark_golden_cases._read_json(str(tmp_path), "--catalog-json")

    big = tmp_path / "big.json"
    big.write_text('{"a": "1234567890"}', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        benchmark_golden_cases._read_json(str(big), "--catalog-json", max_bytes=8)

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"a": "1234567890"}'))
    with pytest.raises(ValueError, match="exceeds maximum size"):
        benchmark_golden_cases._read_json("-", "--catalog-json", max_bytes=8)

    # Positive control: ~ expansion and UTF-8 BOM.
    monkeypatch.setenv("HOME", str(tmp_path))
    bom_cat = tmp_path / "cat.json"
    bom_cat.write_bytes(b"\xef\xbb\xbf" + json.dumps(_minimal_golden_catalog()).encode("utf-8"))
    rc = main(
        [
            "--format",
            "json",
            "benchmark",
            "golden-cases-validate",
            "--catalog-json",
            "~/cat.json",
        ]
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == "benchmark_golden_cases_catalog_v0"

    rows_file = tmp_path / "rows.json"
    rows_file.write_text("[]", encoding="utf-8")
    # Explicit blank optional --catalog-json on curate must fail closed (not silently ignored).
    for argv in (
        ["golden-cases-validate", "--catalog-json", ""],
        ["golden-cases-curate", "--board-rows-json", str(rows_file), "--catalog-json", ""],
        ["golden-cases-curate", "--board-rows-json", ""],
        ["golden-cases-curate", "--goal-id", "   "],
        ["golden-cases-curate", "--board-rows-json", "-", "--catalog-json", "-"],
        ["golden-cases-curate", "--board-rows-json", str(rows_file), "--min-runs", "0"],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--max-cases", "0"],
        ["golden-cases-select", "--catalog-json", "-", "--board-rows-json", "-"],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--board-rows-json", ""],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--benchmark-id", "   "],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--domain-axis", ""],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--signal-axis", "   "],
        ["golden-cases-select", "--catalog-json", str(bom_cat), "--exclude-case", ""],
    ):
        with pytest.raises(SystemExit) as excinfo:
            main(["--format", "json", "benchmark", *argv])
        assert excinfo.value.code == 2
        capsys.readouterr()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO and ~user expansion")
def test_golden_cases_rejects_fifo_and_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo = tmp_path / "cat.fifo"
    os.mkfifo(fifo)
    for bad in (str(fifo), "~nonexistent_loopx_user_1214/cat.json"):
        with pytest.raises(SystemExit) as excinfo:
            main(
                [
                    "--format",
                    "json",
                    "benchmark",
                    "golden-cases-validate",
                    "--catalog-json",
                    bad,
                ]
            )
        assert excinfo.value.code == 2
        capsys.readouterr()


def test_study_cli_rejects_invalid_paths_blank_contract_and_double_stdin(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(json.dumps(_minimal_study_manifest()), encoding="utf-8")
    store_file = tmp_path / "store.jsonl"

    with pytest.raises(ValueError, match="exceeds maximum size"):
        benchmark_study._read_object(str(manifest_file), "--manifest-json", max_bytes=8)

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"a": "1234567890"}'))
    with pytest.raises(ValueError, match="exceeds maximum size"):
        benchmark_study._read_object("-", "--manifest-json", max_bytes=8)

    for argv in (
        ["study-validate", "--manifest-json", ""],
        ["study-validate", "--manifest-json", str(tmp_path)],
        ["upload-readback", "--store", "", "--record-id", "rec-1"],
        ["upload-readback", "--store", "   ", "--record-id", "rec-1"],
        ["upload-readback", "--store", str(tmp_path), "--record-id", "rec-1"],
        ["behavior-report", "--store", "", "--benchmark-id", "b", "--study-id", "s"],
        [
            "study-dashboard",
            "--manifest-json",
            str(manifest_file),
            "--store",
            str(store_file),
            "--four-arm-contract-json",
            "",
        ],
        [
            "study-dashboard",
            "--manifest-json",
            "-",
            "--store",
            str(store_file),
            "--four-arm-contract-json",
            "-",
        ],
    ):
        with pytest.raises(SystemExit) as excinfo:
            main(["--format", "json", "benchmark", *argv])
        assert excinfo.value.code == 2
        capsys.readouterr()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO, symlinks, and ~user expansion")
def test_study_cli_and_store_reject_fifo_dangling_symlink_and_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo = tmp_path / "store.fifo"
    os.mkfifo(fifo)
    dangling = tmp_path / "dangling.jsonl"
    dangling.symlink_to(tmp_path / "missing-target.jsonl")

    for argv in (
        ["study-validate", "--manifest-json", "~nonexistent_loopx_user_1214/m.json"],
        ["study-validate", "--manifest-json", str(fifo)],
        ["upload-readback", "--store", "~nonexistent_loopx_user_1214/store.jsonl", "--record-id", "r1"],
        ["upload-readback", "--store", str(fifo), "--record-id", "r1"],
        ["upload-readback", "--store", str(dangling), "--record-id", "r1"],
    ):
        with pytest.raises(SystemExit) as excinfo:
            main(["--format", "json", "benchmark", *argv])
        assert excinfo.value.code == 2
        capsys.readouterr()


def test_simulate_benchmark_upload_enforces_symmetric_store_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store.jsonl"
    env1 = _minimal_upload_envelope(study_id="study-1", idempotency_key="key-1")
    first = simulate_benchmark_upload(store, env1, execute=True)
    assert first["disposition"] == "accepted"
    assert first["write_performed"] is True
    first_bytes = store.read_bytes()

    # Exact-fit limit for the second upload succeeds, reads back, and replays cleanly.
    env2 = _minimal_upload_envelope(study_id="study-2", idempotency_key="key-2")
    expected_second_row = {
        "schema_version": study_projection.BENCHMARK_LOCAL_UPLOAD_RECORD_SCHEMA_VERSION,
        "provider_revision": 2,
        "envelope": env2,
    }
    exact_second_size = len(first_bytes) + len(
        (json.dumps(expected_second_row, ensure_ascii=False, sort_keys=True) + "\n").encode(
            "utf-8"
        )
    )
    monkeypatch.setattr(study_projection, "MAX_LOCAL_UPLOAD_STORE_BYTES", exact_second_size)
    second = simulate_benchmark_upload(store, env2, execute=True)
    assert second["disposition"] == "accepted"
    assert len(read_benchmark_local_upload_records(store)) == 2
    assert read_benchmark_upload_receipt(store, record_id=str(env2["record_id"]))["ok"] is True
    replay = simulate_benchmark_upload(store, env2, execute=True)
    assert replay["disposition"] == "replayed"
    assert replay["write_performed"] is False

    # A third upload that would cross the limit is rejected BEFORE mutating the store.
    before_reject = store.read_bytes()
    env3 = _minimal_upload_envelope(study_id="study-3", idempotency_key="key-3")
    with pytest.raises(ValueError, match="exceed maximum size"):
        simulate_benchmark_upload(store, env3, execute=True)
    assert store.read_bytes() == before_reject
    assert len(read_benchmark_local_upload_records(store)) == 2

    # Positive control: UTF-8 BOM store remains readable.
    store.write_bytes(b"\xef\xbb\xbf" + before_reject)
    monkeypatch.setattr(study_projection, "MAX_LOCAL_UPLOAD_STORE_BYTES", exact_second_size + 3)
    assert len(read_benchmark_local_upload_records(store)) == 2
