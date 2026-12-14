from __future__ import annotations

import os
from pathlib import Path

import pytest

from loopx.control_plane.agents.host_thread_activity import (
    HostDeliveryScope,
    HostThreadState,
    HostThreadUnknownReason,
)
from loopx.hosts.agy.thread_activity import (
    _read_tail_lines,
    _read_watchdog_confirmed_deliveries,
    antigravity_delivery_evidence,
    find_transcript_prompt_receipt,
    inspect_hooks_missing_antigravity_watchdogs,
    inspect_hooks_unknown_antigravity_watchdogs,
    installed_antigravity_watchdogs,
    observe_antigravity_thread_execution_identity,
    observe_antigravity_threads,
)

POSIX_NON_ROOT = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="requires POSIX non-root permission bits",
)


@POSIX_NON_ROOT
def test_inspect_hooks_watchdogs_survives_unreadable_parent_dir_on_darwin(
    tmp_path: Path,
) -> None:
    locked_home = tmp_path / "agy-home"
    locked_home.mkdir()
    hooks_path = locked_home / "hooks.json"
    hooks_path.write_text('{"loopx": {"Stop": []}}', encoding="utf-8")
    locked_home.chmod(0o000)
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
        locked_home.chmod(0o700)


@POSIX_NON_ROOT
def test_inspect_hooks_watchdogs_rejects_symlink_hooks_config(tmp_path: Path) -> None:
    target = tmp_path / "real-hooks.json"
    target.write_text('{"loopx": {"Stop": []}}', encoding="utf-8")
    link = tmp_path / "hooks.json"
    link.symlink_to(target)

    assert inspect_hooks_missing_antigravity_watchdogs(link, platform="darwin") == []
    assert inspect_hooks_unknown_antigravity_watchdogs(link, platform="darwin") == []


@POSIX_NON_ROOT
def test_installed_watchdogs_survives_unreadable_launch_agents_dir(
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


@POSIX_NON_ROOT
def test_observe_antigravity_threads_and_identity_survive_unreadable_brain_and_conv(
    tmp_path: Path,
) -> None:
    locked_parent = tmp_path / "locked-parent"
    brain = locked_parent / "brain"
    conv = brain / "conv-1"
    logs = conv / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    transcript = logs / "transcript.jsonl"
    transcript.write_text('{"source":"USER"}\n', encoding="utf-8")

    # 1. Unreadable parent above brain_root
    locked_parent.chmod(0o000)
    try:
        observed = observe_antigravity_threads(["conv-1"], brain_root=brain)
        assert observed["conv-1"].state is HostThreadState.UNKNOWN
        assert observed["conv-1"].reason is HostThreadUnknownReason.STORE_UNAVAILABLE
        identity = observe_antigravity_thread_execution_identity(
            "conv-1", brain_root=brain
        )
        assert identity == {"status": "unavailable", "reason": "host_store_unavailable"}
    finally:
        locked_parent.chmod(0o700)

    # 2. Unreadable logs parent above transcript.jsonl
    logs.chmod(0o000)
    try:
        status, lines = _read_tail_lines(transcript, root=brain, max_bytes=4096)
        assert status == "unavailable"
        assert lines == []
        observed_conv = observe_antigravity_threads(["conv-1"], brain_root=brain)
        assert observed_conv["conv-1"].state is HostThreadState.UNKNOWN
        assert (
            observed_conv["conv-1"].reason
            is HostThreadUnknownReason.STORE_UNAVAILABLE
        )
    finally:
        logs.chmod(0o700)


@POSIX_NON_ROOT
def test_delivery_evidence_helpers_survive_unreadable_directories(
    tmp_path: Path,
) -> None:
    locked_parent = tmp_path / "locked"
    state_dir = locked_parent / "state"
    brain = locked_parent / "brain"
    conv = brain / "conv-1"
    state_dir.mkdir(parents=True)
    conv.mkdir(parents=True)

    locked_parent.chmod(0o000)
    try:
        assert (
            _read_watchdog_confirmed_deliveries(
                state_dir, goal_id="g1", agent_id="a1", conversation_id="conv-1"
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
        scope = HostDeliveryScope(
            goal_id="g1", agent_id="a1", host_surface="agy", thread_id="conv-1"
        )
        assert (
            antigravity_delivery_evidence(
                [scope], brain_root=brain, launch_agents_dir=tmp_path / "missing"
            )
            == {}
        )
    finally:
        locked_parent.chmod(0o700)
