from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from examples.control_plane.quota_plan_fixtures import SCOPED_AGENT_ID, write_cli_fixture
from loopx.control_plane.coordination.remote_authority_gateway import inspect_remote_authority


def _assert_registry_unreadable(
    packet: dict[str, object],
    *,
    forbidden_fragments: tuple[str, ...] = (),
) -> None:
    assert packet["schema_version"] == "loopx_remote_authority_inspection_v1"
    assert packet["ok"] is False
    assert packet["status"] == "unavailable"
    assert packet["reason_code"] == "remote_authority_registry_unreadable"
    assert packet["execution_admitted"] is False
    rendered = json.dumps(packet)
    for fragment in forbidden_fragments:
        assert fragment not in rendered


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = {
        **(env if env is not None else os.environ),
        "LOOPX_USAGE_PING": "0",
        "LOOPX_CONTEXT_DELIVERY": "off",
    }
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", "json", *args],
        cwd=str(cwd),
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


@pytest.mark.parametrize("blank_registry", ["", "   ", "\t"])
def test_inspect_remote_authority_rejects_blank_registry_path(
    tmp_path: Path,
    blank_registry: str,
) -> None:
    packet = inspect_remote_authority(Path(blank_registry), "full-speed", SCOPED_AGENT_ID)
    _assert_registry_unreadable(packet)

    if blank_registry.strip() == "" and blank_registry != "":
        completed = _run_cli(
            [
                "--registry",
                blank_registry,
                "remote-authority",
                "inspect",
                "--goal-id",
                "full-speed",
                "--agent-id",
                SCOPED_AGENT_ID,
            ],
            cwd=tmp_path,
        )
        assert completed.returncode == 1, completed.stderr
        assert "Traceback" not in completed.stderr
        _assert_registry_unreadable(json.loads(completed.stdout))


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks and ~user home expansion")
def test_inspect_remote_authority_rejects_broken_symlink_and_missing_user_without_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    # Contrast: normal ~/registry.json expands cleanly and reports disabled (not unreadable).
    home_registry, home_runtime, _ = write_cli_fixture(fake_home / "workspace", scoped_agents=True)
    rel_home = home_registry.relative_to(fake_home)
    normal = inspect_remote_authority(Path(f"~/{rel_home.as_posix()}"), "full-speed", SCOPED_AGENT_ID)
    assert normal["reason_code"] == "remote_authority_disabled"
    assert normal["execution_admitted"] is False

    # Unresolvable ~user path on both empty and non-empty goal_id fails closed without traceback or leak.
    missing_user = "~loopx-missing-account/private-registry.json"
    for goal_id in ("", "full-speed"):
        packet = inspect_remote_authority(Path(missing_user), goal_id, SCOPED_AGENT_ID)
        _assert_registry_unreadable(
            packet,
            forbidden_fragments=("loopx-missing-account", "private-registry.json"),
        )

    # Dangling symlink registry fails closed as registry_unreadable (not goal_unregistered).
    broken_link = tmp_path / "broken-registry.json"
    broken_link.symlink_to(tmp_path / "missing-secret-target.json")
    broken_packet = inspect_remote_authority(broken_link, "full-speed", SCOPED_AGENT_ID)
    _assert_registry_unreadable(
        broken_packet,
        forbidden_fragments=("missing-secret-target.json", str(broken_link)),
    )

    completed = _run_cli(
        [
            "--registry",
            str(broken_link),
            "--runtime-root",
            str(home_runtime),
            "remote-authority",
            "inspect",
            "--goal-id",
            "full-speed",
            "--agent-id",
            SCOPED_AGENT_ID,
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    _assert_registry_unreadable(
        json.loads(completed.stdout),
        forbidden_fragments=("missing-secret-target.json", str(broken_link)),
    )

    # Dangling source_registry inside a global mirror also fails closed as registry_unreadable.
    mirror = tmp_path / "registry.global.json"
    mirror.write_text(
        json.dumps(
            {
                "registry_role": "global-local",
                "common_runtime_root": str(home_runtime),
                "goals": [
                    {
                        "id": "full-speed",
                        "source_registry": str(broken_link),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    mirror_packet = inspect_remote_authority(mirror, "full-speed", SCOPED_AGENT_ID)
    _assert_registry_unreadable(
        mirror_packet,
        forbidden_fragments=("missing-secret-target.json", str(broken_link)),
    )

    # Dangling parent symlink and regular-file parent ancestor also fail closed as registry_unreadable.
    dangling_parent_reg = broken_link / "registry.json"
    _assert_registry_unreadable(
        inspect_remote_authority(dangling_parent_reg, "full-speed", SCOPED_AGENT_ID),
        forbidden_fragments=("missing-secret-target.json", str(broken_link)),
    )
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("x", encoding="utf-8")
    _assert_registry_unreadable(
        inspect_remote_authority(regular_file / "registry.json", "full-speed", SCOPED_AGENT_ID),
        forbidden_fragments=("not-a-dir.txt",),
    )

    # Positive contrast: valid symlink parent directory still resolves cleanly.
    valid_link = tmp_path / "valid-parent-link"
    valid_link.symlink_to(home_registry.parent)
    valid_via_link = inspect_remote_authority(
        valid_link / home_registry.name, "full-speed", SCOPED_AGENT_ID
    )
    assert valid_via_link["reason_code"] == "remote_authority_disabled"
    assert valid_via_link["execution_admitted"] is False
