from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.extensions.lark.presentation import explore_results as explore_results_mod


def _run_cli(
    *argv: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *argv],
        cwd=str(cwd),
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _setup_enabled_lark_env(tmp_path: Path) -> tuple[Path, Path]:
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    registry.write_text(
        json.dumps({"goals": [], "common_runtime_root": str(runtime_root)}),
        encoding="utf-8",
    )
    install = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "extension",
        "install",
        "--bundled",
        "loopx-lark",
        "--execute",
        cwd=tmp_path,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    enable = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "extension",
        "enable",
        "loopx-lark",
        "--execute",
        cwd=tmp_path,
    )
    assert enable.returncode == 0, enable.stdout + enable.stderr
    return registry, runtime_root


def _run_explore_json(
    tmp_path: Path,
    registry: Path,
    runtime_root: Path,
    *explore_args: str,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "explore",
        *explore_args,
        cwd=tmp_path,
        env=env,
    )
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload


def test_feishu_setup_rejects_blank_and_control_flags(tmp_path: Path) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    cases = [
        (["feishu-setup", "--base-name", "   "], "--base-name"),
        (["feishu-setup", "--base-name", "bad\x1fname"], "--base-name"),
        (["feishu-setup", "--cli-bin", "   "], "--cli-bin"),
        (["feishu-setup", "--base-url", "   "], "--base-url"),
        (["feishu-setup", "--base-token", "   "], "--base-token"),
        (["feishu-setup", "--config-path", ""], "--config-path"),
        (["feishu-setup", "--config-path", "   "], "--config-path"),
    ]
    for args, expected_flag in cases:
        rc, payload = _run_explore_json(tmp_path, registry, runtime_root, *args)
        assert rc == 1, args
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")


def test_feishu_visual_configure_rejects_invalid_flags_and_bounds(tmp_path: Path) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    cases = [
        (["feishu-visual-configure", "--whiteboard-token", "   "], "--whiteboard-token"),
        (["feishu-visual-configure", "--docx-token", "   "], "--docx-token"),
        (
            ["feishu-visual-configure", "--whiteboard-token", "wb_1", "--tag", "   "],
            "--tag",
        ),
        (
            [
                "feishu-visual-configure",
                "--whiteboard-token",
                "wb_1",
                "--stage-whiteboard-token",
                "   ",
            ],
            "--stage-whiteboard-token",
        ),
        (
            [
                "feishu-visual-configure",
                "--whiteboard-token",
                "wb_1",
                "--mermaid-node-limit",
                "0",
            ],
            "--mermaid-node-limit",
        ),
        (
            [
                "feishu-visual-configure",
                "--whiteboard-token",
                "wb_1",
                "--stage-capacity",
                "21",
            ],
            "--stage-capacity",
        ),
    ]
    for args, expected_flag in cases:
        rc, payload = _run_explore_json(tmp_path, registry, runtime_root, *args)
        assert rc == 1, args
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")


def test_feishu_sync_rejects_blank_flags_limits_and_corrupt_config(tmp_path: Path) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    corrupt_cfg = tmp_path / "corrupt.json"
    corrupt_cfg.write_text("{not-json", encoding="utf-8")

    cases = [
        (["feishu-sync", "--goal-id", "g1", "--agent-id", "   "], "--agent-id"),
        (["feishu-sync", "--goal-id", "g1", "--finding-limit", "-1"], "--finding-limit"),
        (["feishu-sync", "--goal-id", "g1", "--mermaid-node-limit", "0"], "--mermaid-node-limit"),
        (["feishu-sync", "--goal-id", "g1", "--base-token", "   "], "--base-token"),
        (["feishu-sync", "--goal-id", "g1", "--table-id-nodes", "   "], "--table-id-nodes"),
        (["feishu-sync", "--goal-id", "g1", "--table-id-edges", "   "], "--table-id-edges"),
        (["feishu-sync", "--goal-id", "g1", "--table-id-findings", "   "], "--table-id-findings"),
        (["feishu-sync", "--goal-id", "g1", "--cli-bin", "   "], "--cli-bin"),
        (
            [
                "feishu-sync",
                "--goal-id",
                "g1",
                "--config-path",
                str(corrupt_cfg),
                "--base-token",
                "b_1",
                "--table-id-nodes",
                "t_n",
                "--table-id-edges",
                "t_e",
                "--table-id-findings",
                "t_f",
            ],
            "--config-path",
        ),
    ]
    for args, expected_flag in cases:
        rc, payload = _run_explore_json(tmp_path, registry, runtime_root, *args)
        assert rc == 1, args
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")


def test_feishu_card_rejects_invalid_flags_card_file_and_preserves_corrupt_config(
    tmp_path: Path,
) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    corrupt_cfg = tmp_path / "corrupt-card.json"
    corrupt_cfg.write_text("{broken", encoding="utf-8")
    file_parent = tmp_path / "not-a-dir"
    file_parent.write_text("x", encoding="utf-8")
    broken_link = tmp_path / "broken-card.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")

    cases = [
        (["feishu-card", "--goal-id", "g1", "--agent-id", "   "], "--agent-id"),
        (["feishu-card", "--goal-id", "g1", "--title", "   "], "--title"),
        (["feishu-card", "--goal-id", "g1", "--template", "   "], "--template"),
        (["feishu-card", "--goal-id", "g1", "--message-id", "   "], "--message-id"),
        (
            ["feishu-card", "--goal-id", "g1", "--remember-message-id"],
            "--remember-message-id",
        ),
        (["feishu-card", "--goal-id", "g1", "--finding-limit", "-1"], "--finding-limit"),
        (["feishu-card", "--goal-id", "g1", "--mermaid-node-limit", "0"], "--mermaid-node-limit"),
        (["feishu-card", "--goal-id", "g1", "--card-file", ""], "--card-file"),
        (["feishu-card", "--goal-id", "g1", "--card-file", "   "], "--card-file"),
        (
            ["feishu-card", "--goal-id", "g1", "--card-file", "~loopx-missing-user-xyz/card.json"],
            "--card-file",
        ),
        (["feishu-card", "--goal-id", "g1", "--card-file", str(tmp_path)], "--card-file"),
        (["feishu-card", "--goal-id", "g1", "--card-file", str(broken_link)], "--card-file"),
        (
            ["feishu-card", "--goal-id", "g1", "--card-file", str(file_parent / "card.json")],
            "--card-file",
        ),
        (
            [
                "feishu-card",
                "--goal-id",
                "g1",
                "--config-path",
                str(corrupt_cfg),
                "--message-id",
                "om_123",
                "--remember-message-id",
            ],
            "--config-path",
        ),
    ]
    for args, expected_flag in cases:
        rc, payload = _run_explore_json(tmp_path, registry, runtime_root, *args)
        assert rc == 1, args
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")

    assert not (tmp_path / "   ").exists()
    assert corrupt_cfg.read_text(encoding="utf-8") == "{broken"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
def test_feishu_commands_reject_fifo_and_directory_paths_without_blocking(
    tmp_path: Path,
) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    fifo_path = tmp_path / "board.fifo"
    os.mkfifo(fifo_path)

    for args in (
        ["feishu-setup", "--config-path", str(tmp_path)],
        ["feishu-setup", "--config-path", str(fifo_path)],
        ["feishu-card", "--goal-id", "g1", "--config-path", str(fifo_path)],
        ["feishu-card", "--goal-id", "g1", "--card-file", str(fifo_path)],
    ):
        rc, payload = _run_explore_json(tmp_path, registry, runtime_root, *args)
        assert rc == 1, args
        assert payload["ok"] is False
        assert "regular file" in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")


def test_feishu_commands_positive_with_isolated_home_symlink_and_bom(
    tmp_path: Path,
) -> None:
    registry, runtime_root = _setup_enabled_lark_env(tmp_path)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    real_cfg = fake_home / "real-board.json"
    real_cfg.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps(
            {
                "schema_version": "loopx_lark_explore_local_config_v0",
                "board": {
                    "base_token": "b_ok",
                    "tables": {
                        "nodes": "t_nodes",
                        "edges": "t_edges",
                        "findings": "t_findings",
                    },
                    "cli_bin": "lark-cli",
                    "identity": "user",
                },
            }
        ).encode("utf-8")
    )
    link_cfg = fake_home / "board-link.json"
    link_cfg.symlink_to(real_cfg)
    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

    rc_sync, sync_payload = _run_explore_json(
        tmp_path,
        registry,
        runtime_root,
        "feishu-sync",
        "--goal-id",
        "g_ok",
        "--config-path",
        "~/board-link.json",
        env=env,
    )
    assert rc_sync == 0, sync_payload
    assert sync_payload["ok"] is True

    rc_card, card_payload = _run_explore_json(
        tmp_path,
        registry,
        runtime_root,
        "feishu-card",
        "--goal-id",
        "g_ok",
        "--config-path",
        "~/board-link.json",
        "--title",
        "Explore Map",
        "--template",
        "blue",
        "--message-id",
        "om_456",
        "--remember-message-id",
        "--card-file",
        "~/cards/out.json",
        env=env,
    )
    assert rc_card == 0, card_payload
    assert card_payload["ok"] is True
    assert card_payload["message_id"] == "om_456"
    assert card_payload["message_id_remembered"] is True
    out_card = fake_home / "cards" / "out.json"
    assert out_card.is_file()
    written = json.loads(out_card.read_text(encoding="utf-8"))
    assert written["header"]["title"]["content"] == "Explore Map"


def test_read_lark_explore_local_config_guards_unsafe_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_tilde = explore_results_mod.read_lark_explore_local_config(
        Path("~loopx-missing-user-xyz/board.json")
    )
    assert bad_tilde["ok"] is False
    assert "home directory" in str(bad_tilde["error"])

    dir_res = explore_results_mod.read_lark_explore_local_config(tmp_path)
    assert dir_res["ok"] is False
    assert "directory" in str(dir_res["error"])

    broken = tmp_path / "broken.json"
    broken.symlink_to(tmp_path / "missing.json")
    broken_res = explore_results_mod.read_lark_explore_local_config(broken)
    assert broken_res["ok"] is False
    assert "broken symlink" in str(broken_res["error"])

    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    utf8_res = explore_results_mod.read_lark_explore_local_config(bad_utf8)
    assert utf8_res["ok"] is False
    assert "UTF-8" in str(utf8_res["error"])

    oversized = tmp_path / "oversized.json"
    oversized.write_text('{"board": null}', encoding="utf-8")
    monkeypatch.setattr(explore_results_mod, "_MAX_EXPLORE_LOCAL_CONFIG_BYTES", 4)
    size_res = explore_results_mod.read_lark_explore_local_config(oversized)
    assert size_res["ok"] is False
    assert "maximum size" in str(size_res["error"])

    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "cfg.fifo"
        os.mkfifo(fifo)
        fifo_res = explore_results_mod.read_lark_explore_local_config(fifo)
        assert fifo_res["ok"] is False
        assert "regular file" in str(fifo_res["error"])
