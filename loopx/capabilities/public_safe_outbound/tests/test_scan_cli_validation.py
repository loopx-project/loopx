from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.public_safe_outbound import scan_cli, scanner


def _run_scan_cli(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_bytes: bytes = b"",
) -> subprocess.CompletedProcess[bytes]:
    run_env = os.environ.copy()
    run_env.pop("PUBLIC_SAFE_CONFIG", None)
    if env:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.capabilities.public_safe_outbound.scan_cli", *argv],
        cwd=cwd,
        env=run_env,
        input=stdin_bytes,
        capture_output=True,
        check=False,
        timeout=15,
    )


def test_blank_scan_root_and_conflicting_modes_fail_closed(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    for bad_root in ("", "   "):
        res = _run_scan_cli(["--scan-root", bad_root], cwd=empty_dir)
        assert res.returncode == 2
        assert "Traceback" not in res.stderr.decode("utf-8", errors="replace")

    synthetic_secret = ("sk" + "-abcdefghijklmnopqrstuvwxyz012345\n").encode("utf-8")
    conflict = _run_scan_cli(
        ["--scan-root", str(empty_dir), "--diff"],
        cwd=empty_dir,
        stdin_bytes=synthetic_secret,
    )
    assert conflict.returncode == 2
    assert "Traceback" not in conflict.stderr.decode("utf-8", errors="replace")


def test_dangling_symlink_and_non_directory_parent_scan_root_fail_closed(
    tmp_path: Path,
) -> None:
    dangling = tmp_path / "dangling-root"
    dangling.symlink_to(tmp_path / "missing-target")
    res = _run_scan_cli(["--scan-root", str(dangling)], cwd=tmp_path)
    assert res.returncode == 1
    payload = json.loads(res.stdout.decode("utf-8"))
    assert payload["ok"] is False
    assert payload["unscanned_reasons"] == ["scan_root_missing"]
    assert str(tmp_path) not in res.stdout.decode("utf-8")

    regular_file = tmp_path / "plain.txt"
    regular_file.write_text("ok\n", encoding="utf-8")
    bad_parent = _run_scan_cli(["--scan-root", str(regular_file / "child")], cwd=tmp_path)
    assert bad_parent.returncode == 1
    bad_payload = json.loads(bad_parent.stdout.decode("utf-8"))
    assert bad_payload["ok"] is False
    assert bad_payload["unscanned_reasons"] == ["directory_unreadable"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO and ~user semantics")
def test_posix_fifo_and_unknown_tilde_user_fail_closed_without_blocking(
    tmp_path: Path,
) -> None:
    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)

    fifo_root = _run_scan_cli(["--scan-root", str(fifo)], cwd=tmp_path)
    assert fifo_root.returncode == 1
    payload = json.loads(fifo_root.stdout.decode("utf-8"))
    assert payload["ok"] is False
    assert payload["unscanned_reasons"] == ["content_unreadable"]
    assert str(tmp_path) not in fifo_root.stdout.decode("utf-8")

    unknown_user = _run_scan_cli(
        ["--scan-root", "~loopx-missing-user-xyz/repo"],
        cwd=tmp_path,
    )
    assert unknown_user.returncode == 1
    assert "Traceback" not in unknown_user.stderr.decode("utf-8", errors="replace")
    unknown_payload = json.loads(unknown_user.stdout.decode("utf-8"))
    assert unknown_payload["ok"] is False
    assert unknown_payload["unscanned_reasons"] == ["scan_root_missing"]

    # FIFO passed via PUBLIC_SAFE_CONFIG fails closed without blocking.
    fifo_cfg = _run_scan_cli(
        ["--diff"],
        cwd=tmp_path,
        env={"PUBLIC_SAFE_CONFIG": str(fifo)},
        stdin_bytes=b"clean diff\n",
    )
    assert fifo_cfg.returncode == 1
    cfg_payload = json.loads(fifo_cfg.stdout.decode("utf-8"))
    assert cfg_payload["ok"] is False
    assert cfg_payload["unscanned_reasons"] == ["config_unreadable"]

    # Unknown ~user in PUBLIC_SAFE_CONFIG fails closed without traceback.
    tilde_cfg = _run_scan_cli(
        ["--diff"],
        cwd=tmp_path,
        env={"PUBLIC_SAFE_CONFIG": "~loopx-missing-user-xyz/cfg.json"},
        stdin_bytes=b"clean diff\n",
    )
    assert tilde_cfg.returncode == 1
    assert "Traceback" not in tilde_cfg.stderr.decode("utf-8", errors="replace")
    assert json.loads(tilde_cfg.stdout.decode("utf-8"))["unscanned_reasons"] == [
        "config_unreadable"
    ]


def test_public_safe_config_invalid_utf8_schema_and_size_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    res_utf8 = _run_scan_cli(
        ["--diff"],
        cwd=tmp_path,
        env={"PUBLIC_SAFE_CONFIG": str(bad_utf8)},
        stdin_bytes=b"hello\n",
    )
    assert res_utf8.returncode == 1
    assert "Traceback" not in res_utf8.stderr.decode("utf-8", errors="replace")
    assert json.loads(res_utf8.stdout.decode("utf-8"))["unscanned_reasons"] == [
        "config_unreadable"
    ]

    for idx, bad_doc in enumerate(
        (
            {"internal_domains": 123},
            {"internal_domains": "corp.example"},
            {"internal_domains": [""]},
            {"internal_domains": ["..."]},
            {"internal_url_patterns": [None]},
            {"private_path_prefixes": ["   "]},
            {"credential_patterns": 42},
        )
    ):
        cfg_file = tmp_path / f"bad-schema-{idx}.json"
        cfg_file.write_text(json.dumps(bad_doc), encoding="utf-8")
        res = _run_scan_cli(
            ["--diff"],
            cwd=tmp_path,
            env={"PUBLIC_SAFE_CONFIG": str(cfg_file)},
            stdin_bytes=b"hello\n",
        )
        assert res.returncode == 1
        assert "Traceback" not in res.stderr.decode("utf-8", errors="replace")
        assert json.loads(res.stdout.decode("utf-8"))["unscanned_reasons"] == [
            "config_unreadable"
        ]

    # Whitespace-only PUBLIC_SAFE_CONFIG fails closed.
    ws_res = _run_scan_cli(
        ["--diff"],
        cwd=tmp_path,
        env={"PUBLIC_SAFE_CONFIG": "   "},
        stdin_bytes=b"hello\n",
    )
    assert ws_res.returncode == 1
    assert json.loads(ws_res.stdout.decode("utf-8"))["unscanned_reasons"] == [
        "config_unreadable"
    ]

    # Oversized config fails closed.
    big_cfg = tmp_path / "big-cfg.json"
    big_cfg.write_text(json.dumps({"internal_domains": ["corp.example"]}), encoding="utf-8")
    monkeypatch.setenv("PUBLIC_SAFE_CONFIG", str(big_cfg))
    monkeypatch.setattr(scanner, "MAX_CONFIG_BYTES", 8)
    result = scanner.scan_texts({"a.txt": "clean"})
    assert result.ok is False
    assert result.unscanned == ["config_unreadable"]


def test_positive_controls_tilde_trailing_space_and_bom_config(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    spaced_dir = fake_home / "scan dir "
    spaced_dir.mkdir(parents=True)
    (spaced_dir / "clean.txt").write_text("public safe text\n", encoding="utf-8")
    cfg = fake_home / "markers.json"
    cfg.write_bytes(b'\xef\xbb\xbf{"internal_domains": ["corp.invalid"]}')

    env = {
        "HOME": str(fake_home),
        "USERPROFILE": str(fake_home),
        "PUBLIC_SAFE_CONFIG": "~/markers.json",
    }
    clean = _run_scan_cli(["--scan-root", "~/scan dir "], cwd=tmp_path, env=env)
    assert clean.returncode == 0, clean.stderr.decode("utf-8", errors="replace")
    assert json.loads(clean.stdout.decode("utf-8"))["ok"] is True

    (spaced_dir / "hit.txt").write_text("host=wiki.corp.invalid\n", encoding="utf-8")
    hit = _run_scan_cli(["--scan-root", "~/scan dir "], cwd=tmp_path, env=env)
    assert hit.returncode == 1
    hit_payload = json.loads(hit.stdout.decode("utf-8"))
    assert hit_payload["ok"] is False
    assert hit_payload["hit_count"] == 1
    assert hit_payload["hits"][0]["rule_id"] == "internal_domain"


def test_bounded_diff_stdin_exceeding_limit_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("PUBLIC_SAFE_CONFIG", raising=False)
    monkeypatch.setattr(scan_cli, "MAX_DIFF_BYTES", 32)
    monkeypatch.setattr(sys, "stdin", io.StringIO("x" * 64))
    monkeypatch.setattr(sys, "argv", ["scan_cli", "--diff", "--format", "json"])

    rc = scan_cli.main()
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["unscanned_reasons"] == ["content_too_large"]
