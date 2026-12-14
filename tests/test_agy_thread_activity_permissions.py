from __future__ import annotations

import os
from pathlib import Path

import pytest

from loopx.hosts.agy.thread_activity import (
    _read_watchdog_confirmed_deliveries,
    find_transcript_prompt_receipt,
    inspect_hooks_missing_antigravity_watchdogs,
    inspect_hooks_unknown_antigravity_watchdogs,
    installed_antigravity_watchdogs,
    observe_antigravity_thread_execution_identity,
    observe_antigravity_threads,
)

POSIX_PERMS_ONLY = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="needs non-root POSIX permission bits",
)


@POSIX_PERMS_ONLY
def test_inspect_hooks_antigravity_watchdogs_survives_unreadable_parent_on_darwin(
    tmp_path: Path,
) -> None:
    """Explicit platform='darwin' exercises the macOS hooks.json probe on Linux CI too."""
    agy_home = tmp_path / "agy-home"
    agy_home.mkdir()
    hooks_path = agy_home / "hooks.json"
    hooks_path.write_text("{}", encoding="utf-8")

    agy_home.chmod(0o000)
    try:
        assert (
            inspect_hooks_missing_antigravity_watchdogs(hooks_path, platform="darwin")
            == []
        )
        assert (
            inspect_hooks_unknown_antigravity_watchdogs(hooks_path, platform="darwin")
            == []
        )
    finally:
        agy_home.chmod(0o700)


@POSIX_PERMS_ONLY
def test_installed_antigravity_watchdogs_survives_unreadable_launch_agents_dir(
    tmp_path: Path,
) -> None:
    launch_agents = tmp_path / "LaunchAgents"
    launch_agents.mkdir()
    (launch_agents / "com.loopx.agy-watchdog.demo.plist").write_text(
        "<plist/>", encoding="utf-8"
    )

    launch_agents.chmod(0o000)
    try:
        assert installed_antigravity_watchdogs(launch_agents_dir=launch_agents) == {}
    finally:
        launch_agents.chmod(0o700)

    # Unreadable parent prevents stat() on the directory itself.
    locked_parent = tmp_path / "locked-library"
    nested = locked_parent / "LaunchAgents"
    nested.mkdir(parents=True)
    locked_parent.chmod(0o000)
    try:
        assert installed_antigravity_watchdogs(launch_agents_dir=nested) == {}
    finally:
        locked_parent.chmod(0o700)


@POSIX_PERMS_ONLY
def test_antigravity_read_observers_survive_unreadable_brain_and_state_dirs(
    tmp_path: Path,
) -> None:
    locked_parent = tmp_path / "locked-parent"
    brain = locked_parent / "brain"
    conv_id = "conv-11111111"
    conv = brain / conv_id
    conv.mkdir(parents=True)
    state_dir = locked_parent / "state"
    state_dir.mkdir(parents=True)

    locked_parent.chmod(0o000)
    try:
        observed = observe_antigravity_threads([conv_id], brain_root=brain)
        assert observed[conv_id].state.value == "unknown"

        identity = observe_antigravity_thread_execution_identity(
            conv_id, brain_root=brain
        )
        assert identity == {"status": "unavailable", "reason": "host_store_unavailable"}

        assert (
            _read_watchdog_confirmed_deliveries(
                state_dir,
                goal_id="goal-demo",
                agent_id="agent-demo",
                conversation_id=conv_id,
            )
            == []
        )
        assert (
            find_transcript_prompt_receipt(
                conv_dir=conv,
                brain_root=brain,
                prompt_sha256="a" * 64,
                min_epoch=0.0,
            )
            is None
        )
    finally:
        locked_parent.chmod(0o700)


@POSIX_PERMS_ONLY
def test_inspect_hooks_antigravity_watchdogs_still_rejects_symlink_fail_closed(
    tmp_path: Path,
) -> None:
    target = tmp_path / "real-hooks.json"
    target.write_text(
        '{"loopx":{"Stop":[{"command":"loopx agy-watchdog --goal-id g --agent-id a --conversation-id c"}]}}',
        encoding="utf-8",
    )
    link = tmp_path / "hooks.json"
    link.symlink_to(target)

    assert (
        inspect_hooks_missing_antigravity_watchdogs(
            link, platform="darwin", watchdog_states={}
        )
        == []
    )
