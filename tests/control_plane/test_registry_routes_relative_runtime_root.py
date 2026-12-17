from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.control_plane.runtime.runtime_projection_route import (
    collect_runtime_projection_route_diagnostics,
)
from loopx.history import load_registry


def _seed_project_with_relative_runtime(tmp_path: Path) -> dict[str, Path]:
    project = (tmp_path / "project").resolve()
    runtime_root = (project / ".local" / "runtime").resolve()
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)

    state_file = ".loopx/goals/demo-goal/ACTIVE_GOAL_STATE.md"
    state_path = project / state_file
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        "---\nstatus: active\nupdated_at: 2026-12-14T00:00:00Z\n---\n\n# Demo Goal\n",
        encoding="utf-8",
    )

    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-12-14T00:00:00Z",
                "common_runtime_root": ".local/runtime",
                "goals": [
                    {
                        "id": "demo-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": state_file,
                        "adapter": {
                            "kind": "generic_project_goal_v0",
                            "status": "connected",
                        },
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    other_cwd = (tmp_path / "elsewhere").resolve()
    other_cwd.mkdir(parents=True, exist_ok=True)
    return {
        "project": project,
        "runtime_root": runtime_root,
        "registry_path": registry_path,
        "global_registry_path": runtime_root / "registry.global.json",
        "other_cwd": other_cwd,
    }


def test_sync_projection_route_and_uninstall_resolve_relative_runtime_root_from_other_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project_with_relative_runtime(tmp_path)
    monkeypatch.chdir(paths["other_cwd"])

    # 1. sync-global-registry resolves relative common_runtime_root against project root.
    rc_sync = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "sync-global",
        ]
    )
    assert rc_sync == 0
    sync_payload = json.loads(capsys.readouterr().out)
    assert sync_payload["ok"] is True
    assert Path(sync_payload["runtime_root"]).resolve() == paths["runtime_root"]
    assert Path(sync_payload["global_registry"]).resolve() == paths["global_registry_path"]
    assert paths["global_registry_path"].exists()
    assert not (paths["other_cwd"] / ".local").exists()

    # 2. sync-global-registry error path reports the same project-anchored runtime_root.
    rc_err = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "sync-global",
            "--goal-id",
            "missing-goal",
        ]
    )
    assert rc_err == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False
    assert Path(err_payload["runtime_root"]).resolve() == paths["runtime_root"]
    assert Path(err_payload["global_registry"]).resolve() == paths["global_registry_path"]

    # 3. Runtime projection route diagnostics resolve source_registry relative runtime root
    #    against the source registry project root, not CWD (no false split-runtime drift).
    global_registry = load_registry(paths["global_registry_path"])
    route_diag = collect_runtime_projection_route_diagnostics(
        registry_path=paths["global_registry_path"],
        registry=global_registry,
        runtime_root=paths["runtime_root"],
        goal_id="demo-goal",
    )
    assert route_diag["healthy"] is True
    items = route_diag["items"]
    assert len(items) == 1
    assert items[0]["goal_id"] == "demo-goal"
    assert items[0]["status"] == "single_runtime"
    route = items[0]["route"]
    assert route["status"] == "single_runtime"
    assert route["projection_required"] is False
    assert route["source_runtime_sha256_16"] == route["target_runtime_sha256_16"]

    # 4. uninstall-project removes the Goal from the real project-anchored global registry.
    rc_uninstall = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "uninstall-project",
            "--execute",
        ]
    )
    assert rc_uninstall == 0
    uninstall_payload = json.loads(capsys.readouterr().out)
    assert uninstall_payload["ok"] is True
    assert Path(uninstall_payload["runtime_root"]).resolve() == paths["runtime_root"]
    assert Path(uninstall_payload["global_registry"]).resolve() == paths["global_registry_path"]
    assert json.loads(paths["global_registry_path"].read_text(encoding="utf-8"))["goals"] == []
    assert not (paths["other_cwd"] / ".local").exists()
