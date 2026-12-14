from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands.project import handle_project_command
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("blank_runtime_root", ["", "   ", "\t"])
def test_project_register_rejects_blank_runtime_root_without_mutating_registry(
    tmp_path: Path,
    blank_runtime_root: str,
) -> None:
    registry = tmp_path / "proj" / ".loopx" / "registry.json"
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()

    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            blank_runtime_root,
            "project",
            "register",
            "--project-id",
            "proj-blank-rt",
            "--project-kind",
            "work",
            "--knowledge-root",
            str(knowledge),
            "--goal-id",
            "goal-blank-rt",
            "--objective",
            "obj",
            "--acceptance",
            "acc",
            "--next-effect",
            "next",
            "--stop-condition",
            "stop",
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["changed"] is False
    assert "--runtime-root" in payload["error"]
    assert not registry.exists()
    assert not (tmp_path / "   ").exists()


@pytest.mark.parametrize("blank_knowledge_root", ["", "   ", "\t"])
def test_project_register_rejects_blank_knowledge_root_without_creating_stray_dir(
    tmp_path: Path,
    blank_knowledge_root: str,
) -> None:
    registry = tmp_path / "proj" / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"

    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "project",
            "register",
            "--project-id",
            "proj-blank-kr",
            "--project-kind",
            "work",
            "--knowledge-root",
            blank_knowledge_root,
            "--goal-id",
            "goal-blank-kr",
            "--objective",
            "obj",
            "--acceptance",
            "acc",
            "--next-effect",
            "next",
            "--stop-condition",
            "stop",
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["changed"] is False
    assert "--knowledge-root" in payload["error"]
    assert not registry.exists()
    assert not (tmp_path / "   ").exists()


def test_project_resolve_rejects_blank_runtime_root_and_broken_registry(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")

    blank = _run_cli(
        [
            "--registry",
            str(malformed),
            "--runtime-root",
            "   ",
            "project",
            "resolve",
            "--project-id",
            "p1",
        ],
        cwd=tmp_path,
    )
    assert blank.returncode == 1, blank.stderr
    assert "Traceback" not in blank.stderr
    blank_payload = json.loads(blank.stdout)
    assert blank_payload["ok"] is False
    assert "--runtime-root" in blank_payload["error"]

    for bad_registry in (malformed, tmp_path):
        broken = _run_cli(
            [
                "--registry",
                str(bad_registry),
                "project",
                "resolve",
                "--project-id",
                "p1",
            ],
            cwd=tmp_path,
        )
        assert broken.returncode == 1, broken.stderr
        assert "Traceback" not in broken.stderr
        broken_payload = json.loads(broken.stdout)
        assert broken_payload["ok"] is False
        assert broken_payload["changed"] is False


def test_project_command_catches_local_coordination_authority_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import argparse

    import loopx.cli_commands.project as project_cli

    def _raise_unavailable(**_: object) -> dict[str, object]:
        raise LocalCoordinationAuthorityUnavailable(
            "runtime_root must be an absolute path",
            code="invalid_runtime_root",
            payload={"ok": True, "stage": "authority_read"},
        )

    monkeypatch.setattr(project_cli, "register_project_goal", _raise_unavailable)
    emitted: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="project",
        project_command="register",
        project_id="p1",
        project_kind="work",
        knowledge_root=str(tmp_path),
        goal_id="g1",
        objective="obj",
        non_goal=[],
        acceptance=["acc"],
        unknown=[],
        next_effect="next",
        stop_condition="stop",
        repository=[],
        external_locator=[],
        goal_instance_profile=None,
        operation_id=None,
        registered_agent=[],
        canonical_storage=None,
    )
    code = handle_project_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=str(tmp_path / "runtime"),
        output_format=lambda _: "json",
        print_payload=lambda payload, _fmt, _render: emitted.append(payload),
    )
    assert code == 1
    assert len(emitted) == 1
    assert emitted[0]["ok"] is False
    assert emitted[0]["changed"] is False
    assert emitted[0]["error_code"] == "invalid_runtime_root"
    assert emitted[0]["stage"] == "authority_read"
    assert "absolute path" in str(emitted[0]["error"])
