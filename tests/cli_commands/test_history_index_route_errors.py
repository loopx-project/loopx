from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx import history as history_module
from loopx.cli import main
from loopx.cli_commands import history as history_cli_module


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


@pytest.mark.parametrize(
    "action",
    [
        "inspect-index-duplicates",
        "repair-index-duplicates",
        "rebuild-index-collisions",
    ],
)
def test_history_index_maintenance_uses_one_registry_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    action: str,
) -> None:
    root_v1 = (tmp_path / "runtime-v1").resolve()
    root_v2 = (tmp_path / "runtime-v2").resolve()
    (root_v1 / "goals" / "g1" / "runs").mkdir(parents=True)
    (root_v2 / "goals" / "g2" / "runs").mkdir(parents=True)

    registry_path = tmp_path / "project" / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    v1_payload = {"common_runtime_root": str(root_v1), "goals": [{"id": "g1"}]}
    v2_payload = {"common_runtime_root": str(root_v2), "goals": [{"id": "g2"}]}
    registry_path.write_text(json.dumps(v1_payload), encoding="utf-8")

    orig_load_registry = history_module.load_registry
    reads = 0

    def swap_after_first_read(path: Path) -> dict[str, object]:
        nonlocal reads
        loaded = orig_load_registry(path)
        reads += 1
        if reads == 1:
            replacement = registry_path.with_suffix(".json.next")
            replacement.write_text(json.dumps(v2_payload), encoding="utf-8")
            replacement.replace(registry_path)
        return loaded

    monkeypatch.setattr(history_cli_module, "load_registry", swap_after_first_read)
    monkeypatch.setattr(history_module, "load_registry", swap_after_first_read)

    argv = ["--format", "json", "--registry", str(registry_path), "history", action]
    assert main(argv) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["runtime_root"] == str(root_v1)
    assert payload["checked_goal_count"] == 1
    assert reads == 1
