from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main as cli_main


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> tuple[int, dict[str, object]]:
    rc = cli_main(argv)
    captured = capsys.readouterr()
    return rc, json.loads(captured.out)


def _setup_project_with_relative_runtime(
    tmp_path: Path,
    *,
    goal_id: str = "relative-ops-goal",
    adapter_kind: str = "read_only_project_map_v0",
    adapter_status: str = "connected",
) -> tuple[Path, Path, Path, Path]:
    project = (tmp_path / "project").resolve()
    foreign_cwd = (tmp_path / "foreign_cwd").resolve()
    project.mkdir(parents=True, exist_ok=True)
    foreign_cwd.mkdir(parents=True, exist_ok=True)

    state_file = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        "\n".join(
            [
                f"# Goal: {goal_id}",
                "",
                "## Objective",
                "- Verify cross-CWD relative common_runtime_root anchoring.",
                "",
                "## Next Action",
                "- Keep project operations anchored to the registry project root.",
                "",
            ]
        ),
        encoding="utf-8",
    )

    registry_path = project / ".loopx" / "registry.json"
    goal_entry: dict[str, object] = {
        "id": goal_id,
        "name": "Relative Ops Goal",
        "repo": str(project),
        "state_file": str(state_file),
        "status": "active",
        "adapter": {"kind": adapter_kind, "status": adapter_status},
    }
    _write_json(
        registry_path,
        {
            "schema_version": 1,
            "common_runtime_root": ".loopx-runtime",
            "goals": [goal_entry],
        },
    )

    expected_runtime = (project / ".loopx-runtime").resolve()
    expected_runtime.mkdir(parents=True, exist_ok=True)
    _write_json(
        expected_runtime / "registry.global.json",
        {
            "schema_version": 1,
            "common_runtime_root": str(expected_runtime),
            "goals": [
                {
                    **goal_entry,
                    "source_registry": str(registry_path.resolve()),
                }
            ],
        },
    )
    return project, foreign_cwd, registry_path, expected_runtime


def test_read_only_map_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, foreign_cwd, registry_path, expected_runtime = _setup_project_with_relative_runtime(
        tmp_path
    )
    monkeypatch.chdir(foreign_cwd)

    rc, payload = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "read-only-map",
            "--goal-id",
            "relative-ops-goal",
            "--no-global-sync",
        ],
    )
    assert rc == 0
    assert payload["ok"] is True
    assert payload["appended"] is True
    assert Path(str(payload["runtime_root"])).resolve() == expected_runtime
    json_path = Path(str(payload["json_path"])).resolve()
    assert json_path.exists()
    assert json_path.is_relative_to(expected_runtime / "goals" / "relative-ops-goal" / "runs")
    assert not (foreign_cwd / ".loopx-runtime").exists()

    explicit_override = (tmp_path / "override-runtime").resolve()
    explicit_override.mkdir(parents=True, exist_ok=True)
    rc, override_payload = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(explicit_override),
            "--format",
            "json",
            "read-only-map",
            "--goal-id",
            "relative-ops-goal",
            "--dry-run",
            "--no-global-sync",
        ],
    )
    assert rc == 0
    assert override_payload["ok"] is True
    assert Path(str(override_payload["runtime_root"])).resolve() == explicit_override


def test_backup_state_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, foreign_cwd, registry_path, expected_runtime = _setup_project_with_relative_runtime(
        tmp_path
    )
    explicit_override = (tmp_path / "override-runtime").resolve()
    explicit_override.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty-codex-home"))
    monkeypatch.chdir(foreign_cwd)

    rc, plan = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "backup-state",
            "--project",
            str(project),
            "--no-automations",
            "--no-skills",
        ],
    )
    assert rc == 0
    assert plan["ok"] is True
    assert plan["dry_run"] is True
    assert Path(str(plan["runtime_root"])).resolve() == expected_runtime
    assert Path(str(plan["output_dir"])).resolve() == (expected_runtime / "backups")
    discovery = plan["registry_discovery"]
    assert isinstance(discovery, dict)
    assert Path(str(discovery["global_registry"])).resolve() == (
        expected_runtime / "registry.global.json"
    )
    assert discovery["goal_count"] == 1
    assert not (foreign_cwd / ".loopx-runtime").exists()

    rc, override_plan = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(explicit_override),
            "--format",
            "json",
            "backup-state",
            "--project",
            str(project),
            "--no-automations",
            "--no-skills",
        ],
    )
    assert rc == 0
    assert override_plan["ok"] is True
    assert Path(str(override_plan["runtime_root"])).resolve() == explicit_override


def test_upgrade_plan_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, foreign_cwd, registry_path, expected_runtime = _setup_project_with_relative_runtime(
        tmp_path
    )
    explicit_override = (tmp_path / "override-runtime").resolve()
    explicit_override.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "empty-codex-home"))
    monkeypatch.chdir(foreign_cwd)

    rc, plan = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "upgrade-plan",
        ],
    )
    assert rc == 0
    assert plan["ok"] is True
    assert Path(str(plan["runtime_root"])).resolve() == expected_runtime
    assert not (foreign_cwd / ".loopx-runtime").exists()

    rc, override_plan = _run_cli(
        capsys,
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(explicit_override),
            "--format",
            "json",
            "upgrade-plan",
        ],
    )
    assert rc == 0
    assert override_plan["ok"] is True
    assert Path(str(override_plan["runtime_root"])).resolve() == explicit_override
