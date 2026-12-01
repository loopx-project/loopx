from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main


@pytest.mark.parametrize(
    ("action", "extra_args", "expected_error_fragment"),
    [
        ("inspect-index-duplicates", (), "utf-8"),
        ("repair-index-duplicates", (), "utf-8"),
        ("rebuild-index-collisions", (), "utf-8"),
        (
            "rebuild-index-collisions",
            ("--execute", "--review-plan-json", "missing-review-plan.json"),
            "missing-review-plan.json",
        ),
    ],
)
def test_history_index_maintenance_preserves_resolved_runtime_root_on_downstream_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    action: str,
    extra_args: tuple[str, ...],
    expected_error_fragment: str,
) -> None:
    runtime_root = (tmp_path / "isolated-runtime").resolve()
    registry_path = tmp_path / "project" / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps({"common_runtime_root": str(runtime_root), "goals": [{"id": "g"}]}),
        encoding="utf-8",
    )
    index_path = runtime_root / "goals" / "g" / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(b"\xff\xfe\n")

    resolved_extra = [
        str(tmp_path / arg) if arg == "missing-review-plan.json" else arg
        for arg in extra_args
    ]
    argv = [
        "--format",
        "json",
        "--registry",
        str(registry_path),
        "history",
        action,
        "--goal-id",
        "g",
        *resolved_extra,
    ]

    assert main(argv) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["runtime_root"] == str(runtime_root)
    assert expected_error_fragment in payload["error"].lower()
