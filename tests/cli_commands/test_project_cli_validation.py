from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands.project import handle_project_command
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        env=env,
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_project_commands_handle_home_expansion_and_missing_user_without_traceback(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    knowledge = fake_home / "knowledge"
    knowledge.mkdir(parents=True)
    registry = tmp_path / "proj" / ".loopx" / "registry.json"
    env = {**os.environ, "HOME": str(fake_home)}

    registered = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "project",
            "register",
            "--project-id",
            "proj-home-expand",
            "--project-kind",
            "work",
            "--knowledge-root",
            "~/knowledge",
            "--goal-id",
            "goal-home-expand",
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
        env=env,
    )
    assert registered.returncode == 0, registered.stderr
    assert "Traceback" not in registered.stderr
    registered_payload = json.loads(registered.stdout)
    assert registered_payload["ok"] is True
    assert registry.exists()
    registry_bytes_before = registry.read_bytes()

    resolved_ok = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "project",
            "resolve",
            "--project-id",
            "proj-home-expand",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert resolved_ok.returncode == 0, resolved_ok.stderr
    assert "Traceback" not in resolved_ok.stderr
    resolved_ok_payload = json.loads(resolved_ok.stdout)
    assert resolved_ok_payload["ok"] is True

    missing_user_resolve = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~loopx-missing-account/runtime",
            "project",
            "resolve",
            "--project-id",
            "proj-home-expand",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert missing_user_resolve.returncode == 1, missing_user_resolve.stderr
    assert "Traceback" not in missing_user_resolve.stderr
    resolve_err = json.loads(missing_user_resolve.stdout)
    assert resolve_err["ok"] is False
    assert resolve_err["changed"] is False
    assert resolve_err["registry"] == str(registry)
    assert "--runtime-root" in resolve_err["error"]
    assert registry.read_bytes() == registry_bytes_before

    missing_user_register = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "project",
            "register",
            "--project-id",
            "proj-missing-user-kr",
            "--project-kind",
            "work",
            "--knowledge-root",
            "~loopx-missing-account/knowledge",
            "--goal-id",
            "goal-missing-user-kr",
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
        env=env,
    )
    assert missing_user_register.returncode == 1, missing_user_register.stderr
    assert "Traceback" not in missing_user_register.stderr
    register_err = json.loads(missing_user_register.stdout)
    assert register_err["ok"] is False
    assert register_err["changed"] is False
    assert "--knowledge-root" in register_err["error"]
    assert registry.read_bytes() == registry_bytes_before
