"""Fail-closed I/O tests for offline automation prompt migration, recovery, and CLI plan files."""

from __future__ import annotations

from argparse import Namespace
import json
import os
from pathlib import Path
import shutil

import pytest

from loopx.cli_commands import automation_prompts as cli
from loopx.control_plane.heartbeat import automation_upgrade as upgrade
from test_automation_prompt_upgrade import fixture


_POSIX = os.name == "posix"


def test_apply_offline_rejects_traversal_id_before_journal_touch(tmp_path: Path) -> None:
    home, _, _, _, prompt = fixture(tmp_path)
    with pytest.raises(ValueError, match="invalid automation id"):
        upgrade.apply_offline(
            home=home,
            automation_id="../escape",
            expected_prompt_sha256=upgrade.digest(prompt),
            desired_prompt="new",
        )
    assert not (home / "loopx-automation-backups").exists()


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_build_plan_and_apply_reject_symlinked_automations_dir_and_fifo_manifest(
    tmp_path: Path,
) -> None:
    home, path, _, registry, prompt = fixture(tmp_path)
    external = tmp_path / "external-automations"
    shutil.move(str(home / "automations"), str(external))
    (home / "automations").symlink_to(external)

    with pytest.raises(ValueError, match="symlink"):
        upgrade.build_plan(registry=registry, home=home)
    with pytest.raises(ValueError, match="symlink"):
        upgrade.apply_offline(
            home=home,
            automation_id="watch",
            expected_prompt_sha256=upgrade.digest(prompt),
            desired_prompt="new",
        )

    # Restore real directory and replace manifest with FIFO -> must fail closed without hanging
    (home / "automations").unlink()
    shutil.move(str(external), str(home / "automations"))
    path.unlink()
    os.mkfifo(path)

    plan = upgrade.build_plan(registry=registry, home=home)
    assert plan["entries"][0]["status"] == "blocked"
    assert "non-regular" in plan["entries"][0]["reason"]
    with pytest.raises(ValueError, match="non-regular"):
        upgrade.apply_offline(
            home=home,
            automation_id="watch",
            expected_prompt_sha256=upgrade.digest(prompt),
            desired_prompt="new",
        )


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_apply_and_recover_reject_dangling_symlink_directory_fifo_and_oversized_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, path, _, _, prompt = fixture(tmp_path)
    external = tmp_path / "external"
    external.mkdir()

    # Dangling symlink at journal path blocks apply_offline
    backups = home / "loopx-automation-backups"
    backups.mkdir()
    journal = backups / "watch.json"
    journal.symlink_to(external / "missing-journal.json")
    with pytest.raises(ValueError, match="symlink"):
        upgrade.apply_offline(
            home=home,
            automation_id="watch",
            expected_prompt_sha256=upgrade.digest(prompt),
            desired_prompt="new",
        )
    assert not (external / "missing-journal.json").exists()

    # Directory at journal path blocks apply_offline and recover_offline
    journal.unlink()
    journal.mkdir()
    with pytest.raises(ValueError, match="non-regular"):
        upgrade.apply_offline(
            home=home,
            automation_id="watch",
            expected_prompt_sha256=upgrade.digest(prompt),
            desired_prompt="new",
        )
    with pytest.raises(ValueError, match="non-regular"):
        upgrade.recover_offline(home=home, automation_id="watch", rollback=True)

    # Normal apply creates journal; oversized journal and FIFO journal block recover_offline
    journal.rmdir()
    result = upgrade.apply_offline(
        home=home,
        automation_id="watch",
        expected_prompt_sha256=upgrade.digest(prompt),
        desired_prompt="new-prompt",
    )
    assert result["status"] == "updated"

    monkeypatch.setattr(upgrade, "_MAX_JOURNAL_BYTES", 32)
    with pytest.raises(ValueError, match="exceeds the supported offline size"):
        upgrade.recover_offline(home=home, automation_id="watch", rollback=True)
    monkeypatch.setattr(upgrade, "_MAX_JOURNAL_BYTES", 2 * 1024 * 1024)

    # Symlinked automations dir during recover_offline fails closed
    external_auto = tmp_path / "ext-auto"
    shutil.move(str(home / "automations"), str(external_auto))
    (home / "automations").symlink_to(external_auto)
    with pytest.raises(ValueError, match="symlink"):
        upgrade.recover_offline(home=home, automation_id="watch", rollback=True)

    # Restore and verify FIFO journal fails closed without hanging
    (home / "automations").unlink()
    shutil.move(str(external_auto), str(home / "automations"))
    saved_bytes = journal.read_bytes()
    journal.unlink()
    os.mkfifo(journal)
    with pytest.raises(ValueError, match="non-regular"):
        upgrade.recover_offline(home=home, automation_id="watch", rollback=True)

    # Restore valid journal and verify normal rollback still succeeds
    journal.unlink()
    journal.write_bytes(saved_bytes)
    recovered = upgrade.recover_offline(home=home, automation_id="watch", rollback=True)
    assert recovered["status"] == "rolled_back"
    assert prompt in path.read_text(encoding="utf-8")


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_cli_plan_file_fails_closed_on_symlinks_fifos_and_oversized_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _, _, registry, _ = fixture(tmp_path)
    external = tmp_path / "external"
    external.mkdir()
    monkeypatch.setattr(cli, "_require_offline", lambda: None)

    # Symlinked --plan-file destination is rejected by `plan`
    target_link = tmp_path / "plan-link.json"
    target_link.symlink_to(external / "escaped.json")
    plan_args = Namespace(
        codex_home=home,
        action="plan",
        execute=False,
        offline=False,
        plan_file=target_link,
        automation_id=[],
        runtime_root=None,
        cli_bin="loopx",
    )
    with pytest.raises(ValueError, match="symlink"):
        cli.run(plan_args, registry)
    assert not (external / "escaped.json").exists()

    # Symlinked --plan-file input is rejected by `apply` and `sync-installed --execute`
    real_plan = external / "real-plan.json"
    real_plan.write_text(json.dumps(upgrade.build_plan(registry=registry, home=home)), encoding="utf-8")
    input_link = tmp_path / "input-link.json"
    input_link.symlink_to(real_plan)

    apply_args = Namespace(
        codex_home=home,
        action="apply",
        execute=True,
        offline=True,
        plan_file=input_link,
        automation_id=[],
        runtime_root=None,
        cli_bin="loopx",
    )
    with pytest.raises(ValueError, match="symlink"):
        cli.run(apply_args, registry)

    sync_args = Namespace(
        codex_home=home,
        action="sync-installed",
        execute=True,
        offline=False,
        plan_file=input_link,
        automation_id=[],
        runtime_root=None,
        cli_bin="loopx",
    )
    with pytest.raises(ValueError, match="symlink"):
        cli.run(sync_args, registry)

    # FIFO and oversized --plan-file fail closed on apply
    fifo_plan = tmp_path / "plan.fifo"
    os.mkfifo(fifo_plan)
    apply_args.plan_file = fifo_plan
    with pytest.raises(ValueError, match="non-regular"):
        cli.run(apply_args, registry)

    oversized_plan = tmp_path / "oversized-plan.json"
    oversized_plan.write_text(json.dumps(upgrade.build_plan(registry=registry, home=home)), encoding="utf-8")
    monkeypatch.setattr(upgrade, "MAX_PLAN_FILE_BYTES", 32)
    apply_args.plan_file = oversized_plan
    with pytest.raises(ValueError, match="exceeds the supported offline size"):
        cli.run(apply_args, registry)
