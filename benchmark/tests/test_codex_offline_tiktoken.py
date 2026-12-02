"""Tests for offline tiktoken staging, preflight verification, and bundled cache discovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver import epoch_prefetch
from loopx.control_plane.turn_driver.epoch_prefetch import (
    _TIKTOKEN_ENCODING_CACHE_SPECS,
    count_verifiable_tokens,
    is_valid_tiktoken_cache_dir,
    tiktoken_cache_filename,
)

_O200K_SHA256 = _TIKTOKEN_ENCODING_CACHE_SPECS["o200k_base"][1]


def _import_codex_offline():
    pytest.importorskip("harbor")
    from benchmark.runtime.codex_offline import (
        portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        stage_portable_python,
        verify_portable_python_tokenizer,
    )

    return (
        portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        stage_portable_python,
        verify_portable_python_tokenizer,
    )


def _find_real_o200k_base_file() -> Path | None:
    fname = tiktoken_cache_filename("o200k_base")
    candidates: list[Path] = []
    for env_key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        raw = os.environ.get(env_key)
        if raw:
            candidates.append(Path(raw))
    candidates.extend(
        [
            Path(tempfile.gettempdir()) / "data-gym-cache",
            Path.home() / ".cache" / "tiktoken",
            Path(sys.prefix) / "tiktoken-cache",
            Path(sys.prefix) / "share" / "tiktoken-cache",
        ]
    )
    portable = os.environ.get("LOOPX_PORTABLE_PYTHON")
    if portable:
        candidates.extend(
            [
                Path(portable) / "tiktoken-cache",
                Path(portable) / "share" / "tiktoken-cache",
            ]
        )
    for directory in candidates:
        candidate = directory / fname
        try:
            if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() == _O200K_SHA256:
                return candidate
        except OSError:
            continue
    return None


def _require_real_o200k_base_file() -> Path:
    found = _find_real_o200k_base_file()
    if found is None:
        pytest.skip("real cached o200k_base.tiktoken file not available offline")
    return found


def _make_fake_portable_python(root: Path, *, with_tiktoken: bool = True) -> Path:
    py_root = root / "portable-python"
    if with_tiktoken:
        pkg = py_root / "lib" / "python3.12" / "site-packages" / "tiktoken"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
    else:
        (py_root / "lib" / "python3.12" / "site-packages").mkdir(parents=True, exist_ok=True)
    return py_root


class _FakeUploadEnv:
    def __init__(self, remote_root: Path | None = None) -> None:
        self.uploads: list[tuple[str, Path, str]] = []
        self.remote_root = remote_root

    def _map_remote(self, target: str) -> Path:
        assert self.remote_root is not None
        return self.remote_root / target.lstrip("/")

    async def upload_dir(self, source_dir: Path, target_dir: str) -> None:
        src = Path(source_dir)
        self.uploads.append(("dir", src, target_dir))
        if self.remote_root is not None:
            dst = self._map_remote(target_dir)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst, dirs_exist_ok=True)

    async def upload_file(self, source_path: Path, target_path: str) -> None:
        src = Path(source_path)
        self.uploads.append(("file", src, target_path))
        if self.remote_root is not None:
            dst = self._map_remote(target_path)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    async def exec(self, command: str, **_kwargs: object):
        from types import SimpleNamespace
        from benchmark.runtime.harbor import _PYTHON

        assert self.remote_root is not None
        translated = command.replace(_PYTHON, str(self._map_remote(_PYTHON)))
        proc = subprocess.run(["bash", "-c", translated], capture_output=True, text=True)
        return SimpleNamespace(
            stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode
        )


def _make_harbor_unix_tar_env(remote_root: Path):
    import logging
    from types import SimpleNamespace
    from harbor.environments.base import ExecResult
    from harbor.environments.docker.docker_unix import UnixOps
    from benchmark.runtime.harbor import _PYTHON

    class _HarborUnixTarEnv:
        def __init__(self, root: Path) -> None:
            self.remote_root = root
            self.ops = UnixOps(SimpleNamespace(logger=logging.getLogger("test_harbor_unix")))

        def _map_remote(self, target: str) -> Path:
            return self.remote_root / target.lstrip("/")

        async def upload_dir(self, source_dir: Path, target_dir: str) -> None:
            dst = self._map_remote(target_dir)
            dst.mkdir(parents=True, exist_ok=True)
            tar_bytes = self.ops._tar_dir_contents(source_dir)
            subprocess.run(
                ["tar", "-xf", "-", "-C", str(dst)],
                input=tar_bytes,
                check=True,
            )

        async def upload_file(self, source_path: Path, target_path: str) -> None:
            mapped_target = str(self._map_remote(target_path))
            mapped_dir = self._map_remote(target_path)
            target_is_dir = mapped_dir.is_dir() and not mapped_dir.is_symlink()
            target_dir, target_name = self.ops._container_file_target(
                source_path, mapped_target, target_is_dir=target_is_dir
            )
            subprocess.run(["mkdir", "-p", target_dir], check=True)
            tar_bytes = self.ops._tar_file(source_path, target_name)
            subprocess.run(
                ["tar", "-xf", "-", "-C", target_dir],
                input=tar_bytes,
                check=True,
            )

        async def exec(self, command: str, **_kwargs: object) -> ExecResult:
            translated = command.replace(_PYTHON, str(self._map_remote(_PYTHON)))
            proc = subprocess.run(["bash", "-c", translated], capture_output=True, text=True)
            return ExecResult(
                stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode
            )

    return _HarborUnixTarEnv(remote_root)


def _run_isolated_offline_counter(
    *,
    env_updates: dict[str, str | None],
    sys_prefix: Path | None = None,
    fake_tempdir: Path | None = None,
    second_call_env: dict[str, str | None] | None = None,
) -> dict[str, object]:
    repo_root = str(Path(__file__).resolve().parents[2])
    env = {k: v for k, v in os.environ.items() if k not in {"TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"}}
    for key, val in env_updates.items():
        if val is None:
            env.pop(key, None)
        else:
            env[key] = val
    env["PYTHONPATH"] = repo_root

    script = """
import json, os, sys, tempfile
import tiktoken.load, tiktoken.registry
from loopx.control_plane.turn_driver.epoch_prefetch import (
    _resolve_bundled_tiktoken_cache_dir,
    count_verifiable_tokens,
)

downloads = 0
def _blocked_read_file(blobpath: str) -> bytes:
    global downloads
    downloads += 1
    raise RuntimeError(f"offline download blocked: {blobpath}")

tiktoken.load.read_file = _blocked_read_file

sys_prefix_arg = sys.argv[1]
fake_tmp_arg = sys.argv[2]
second_env_json = sys.argv[3]
if sys_prefix_arg:
    sys.prefix = sys_prefix_arg
if fake_tmp_arg:
    tempfile.gettempdir = lambda: fake_tmp_arg

resolved_bundled = _resolve_bundled_tiktoken_cache_dir("o200k_base")
res1 = count_verifiable_tokens("hello offline fold world")
out = {
    "resolved_bundled": str(resolved_bundled) if resolved_bundled is not None else None,
    "count1": res1[0] if res1 else None,
    "downloads_after_1": downloads,
    "tiktoken_env_present_after_1": "TIKTOKEN_CACHE_DIR" in os.environ,
    "tiktoken_env_after_1": os.environ.get("TIKTOKEN_CACHE_DIR"),
}
if second_env_json:
    updates = json.loads(second_env_json)
    for k, v in updates.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    tiktoken.registry.ENCODINGS.clear()
    res2 = count_verifiable_tokens("hello offline fold world")
    out["count2"] = res2[0] if res2 else None
    out["downloads_after_2"] = downloads
    out["tiktoken_env_after_2"] = os.environ.get("TIKTOKEN_CACHE_DIR")
print(json.dumps(out))
"""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            str(sys_prefix) if sys_prefix is not None else "",
            str(fake_tempdir) if fake_tempdir is not None else "",
            json.dumps(second_call_env) if second_call_env is not None else "",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def test_tiktoken_cache_filename_and_hash_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    o200k = tiktoken_cache_filename("o200k_base")
    harmony = tiktoken_cache_filename("o200k_harmony")
    cl100k = tiktoken_cache_filename("cl100k_base")
    assert len(o200k) == 40
    assert o200k == harmony
    assert o200k != cl100k
    with pytest.raises(ValueError, match="Unsupported tiktoken encoding"):
        tiktoken_cache_filename("nonexistent_encoding")

    valid_bytes = b"valid-test-bpe"
    monkeypatch.setitem(
        epoch_prefetch._TIKTOKEN_ENCODING_CACHE_SPECS,
        "o200k_base",
        (
            _TIKTOKEN_ENCODING_CACHE_SPECS["o200k_base"][0],
            hashlib.sha256(valid_bytes).hexdigest(),
        ),
    )

    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    (incomplete / "unrelated.txt").write_text("junk", encoding="utf-8")
    assert is_valid_tiktoken_cache_dir(incomplete, encoding_name="o200k_base") is False

    corrupt = tmp_path / "corrupt"
    corrupt.mkdir()
    (corrupt / o200k).write_bytes(b"corrupted-bpe")
    assert is_valid_tiktoken_cache_dir(corrupt, encoding_name="o200k_base") is False

    valid_dir = tmp_path / "valid"
    valid_dir.mkdir()
    (valid_dir / o200k).write_bytes(valid_bytes)
    assert is_valid_tiktoken_cache_dir(valid_dir, encoding_name="o200k_base") is True


def test_portable_python_has_tiktoken_and_verify_skips_incomplete_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        _stage_portable_python,
        verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    valid_bytes = b"valid-test-bpe"
    monkeypatch.setitem(
        epoch_prefetch._TIKTOKEN_ENCODING_CACHE_SPECS,
        "o200k_base",
        (
            _TIKTOKEN_ENCODING_CACHE_SPECS["o200k_base"][0],
            hashlib.sha256(valid_bytes).hexdigest(),
        ),
    )
    fname = tiktoken_cache_filename("o200k_base")

    with_pkg = _make_fake_portable_python(tmp_path / "with", with_tiktoken=True)
    without_pkg = _make_fake_portable_python(tmp_path / "without", with_tiktoken=False)
    assert portable_python_has_tiktoken(with_pkg) is True
    assert portable_python_has_tiktoken(without_pkg) is False
    assert portable_python_has_tiktoken(tmp_path / "missing") is False

    with pytest.raises(RuntimeError, match="lacks tiktoken"):
        verify_portable_python_tokenizer(without_pkg)

    # Incomplete primary tiktoken-cache must be skipped in favor of valid share/tiktoken-cache.
    (with_pkg / "tiktoken-cache").mkdir()
    (with_pkg / "tiktoken-cache" / "other.txt").write_text("not-o200k", encoding="utf-8")
    share_cache = with_pkg / "share" / "tiktoken-cache"
    share_cache.mkdir(parents=True)
    (share_cache / fname).write_bytes(valid_bytes)
    assert resolve_tiktoken_cache_dir(with_pkg) == share_cache.resolve()
    assert verify_portable_python_tokenizer(with_pkg) == share_cache.resolve()


def test_stage_portable_python_scopes_and_verifies_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    valid_bytes = b"valid-test-bpe"
    monkeypatch.setitem(
        epoch_prefetch._TIKTOKEN_ENCODING_CACHE_SPECS,
        "o200k_base",
        (
            _TIKTOKEN_ENCODING_CACHE_SPECS["o200k_base"][0],
            hashlib.sha256(valid_bytes).hexdigest(),
        ),
    )
    fname = tiktoken_cache_filename("o200k_base")

    # 1) include_tiktoken_cache=False (default / non-LoopX / SForge best-only) does not stage cache.
    py_plain = _make_fake_portable_python(tmp_path / "plain", with_tiktoken=True)
    ext_cache = tmp_path / "ext-cache"
    ext_cache.mkdir()
    (ext_cache / fname).write_bytes(valid_bytes)
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_plain))
    monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(ext_cache))
    env_off = _FakeUploadEnv(tmp_path / "remote-off")
    assert asyncio.run(stage_portable_python(env_off, _PYTHON)) is None
    assert [op[0] for op in env_off.uploads] == ["dir"]

    # 2) include_tiktoken_cache=True with incomplete primary cache and valid share cache exports share path.
    py_share = _make_fake_portable_python(tmp_path / "share", with_tiktoken=True)
    (py_share / "tiktoken-cache").mkdir()
    (py_share / "tiktoken-cache" / "junk.txt").write_text("junk", encoding="utf-8")
    (py_share / "share" / "tiktoken-cache").mkdir(parents=True)
    (py_share / "share" / "tiktoken-cache" / fname).write_bytes(valid_bytes)
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_share))
    env_share = _FakeUploadEnv(tmp_path / "remote-share")
    staged_share = asyncio.run(
        stage_portable_python(env_share, _PYTHON, include_tiktoken_cache=True)
    )
    assert staged_share == f"{_PYTHON}/share/tiktoken-cache"

    # 3) Corrupt file occupying primary tiktoken-cache/<fname> -> avoids collision and stages to share/tiktoken-cache.
    py_ext = _make_fake_portable_python(tmp_path / "ext-py", with_tiktoken=True)
    (py_ext / "tiktoken-cache").mkdir()
    (py_ext / "tiktoken-cache" / fname).write_bytes(b"corrupt")
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_ext))
    env_ext = _FakeUploadEnv(tmp_path / "remote-ext")
    staged_ext = asyncio.run(
        stage_portable_python(env_ext, _PYTHON, include_tiktoken_cache=True)
    )
    assert staged_ext == f"{_PYTHON}/share/tiktoken-cache"
    assert is_valid_tiktoken_cache_dir(
        (tmp_path / "remote-ext" / _PYTHON.lstrip("/") / "share" / "tiktoken-cache"),
        encoding_name="o200k_base",
    )

    # 4) No valid cache anywhere -> returns None and BenchmarkCodex does not export TIKTOKEN_CACHE_DIR.
    monkeypatch.delenv("LOOPX_TIKTOKEN_CACHE_DIR", raising=False)
    monkeypatch.setattr(
        "benchmark.runtime.codex_offline.Path",
        lambda p: (tmp_path / "no-tmp") if p == "/tmp/data-gym-cache" else Path(p),
    )
    env_none = _FakeUploadEnv(tmp_path / "remote-none")
    assert asyncio.run(stage_portable_python(env_none, _PYTHON, include_tiktoken_cache=True)) is None

    agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
    assert "TIKTOKEN_CACHE_DIR" not in agent._worker_env(cwd="/app")
    agent._tiktoken_cache_dir = staged_share
    assert agent._worker_env(cwd="/app")["TIKTOKEN_CACHE_DIR"] == staged_share


def test_real_tiktoken_preserves_explicit_empty_opt_out_without_env_pollution(
    tmp_path: Path,
) -> None:
    real_bpe = _require_real_o200k_base_file()
    prefix = tmp_path / "prefix"
    bundled = prefix / "tiktoken-cache"
    bundled.mkdir(parents=True)
    shutil.copy2(real_bpe, bundled / real_bpe.name)

    # Explicit TIKTOKEN_CACHE_DIR="" must stay disabled (attempted download -> fails closed -> None).
    opt_out = _run_isolated_offline_counter(
        env_updates={"TIKTOKEN_CACHE_DIR": ""},
        sys_prefix=prefix,
    )
    assert opt_out["count1"] is None
    assert opt_out["downloads_after_1"] == 1
    assert opt_out["tiktoken_env_after_1"] == ""

    # Unset env resolves bundled cache with 0 downloads and pops temporary env key afterwards
    # so a subsequent call with TIKTOKEN_CACHE_DIR="" is not polluted.
    clean = _run_isolated_offline_counter(
        env_updates={},
        sys_prefix=prefix,
        second_call_env={"TIKTOKEN_CACHE_DIR": ""},
    )
    assert clean["count1"] == 4
    assert clean["downloads_after_1"] == 0
    assert clean["tiktoken_env_present_after_1"] is False
    assert clean["count2"] is None
    assert clean["downloads_after_2"] == 1
    assert clean["tiktoken_env_after_2"] == ""


def test_real_tiktoken_incomplete_bundled_cache_falls_through_to_default_or_share(
    tmp_path: Path,
) -> None:
    real_bpe = _require_real_o200k_base_file()

    # Case A: incomplete primary cache + valid share/tiktoken-cache -> picks share and counts 4.
    prefix_share = tmp_path / "prefix-share"
    (prefix_share / "tiktoken-cache").mkdir(parents=True)
    (prefix_share / "tiktoken-cache" / "junk.txt").write_text("not-o200k", encoding="utf-8")
    share_dir = prefix_share / "share" / "tiktoken-cache"
    share_dir.mkdir(parents=True)
    shutil.copy2(real_bpe, share_dir / real_bpe.name)

    share_res = _run_isolated_offline_counter(env_updates={}, sys_prefix=prefix_share)
    assert share_res["resolved_bundled"] == str(share_dir.resolve())
    assert share_res["count1"] == 4
    assert share_res["downloads_after_1"] == 0

    # Case B: incomplete bundled cache + valid system default cache -> Core returns None for bundled
    # so tiktoken reads default data-gym-cache and still counts 4 with 0 downloads.
    prefix_bad = tmp_path / "prefix-bad"
    (prefix_bad / "tiktoken-cache").mkdir(parents=True)
    (prefix_bad / "tiktoken-cache" / real_bpe.name).write_bytes(b"corrupt")
    fake_tmp = tmp_path / "fake-tmp"
    default_cache = fake_tmp / "data-gym-cache"
    default_cache.mkdir(parents=True)
    shutil.copy2(real_bpe, default_cache / real_bpe.name)

    fallback_res = _run_isolated_offline_counter(
        env_updates={},
        sys_prefix=prefix_bad,
        fake_tempdir=fake_tmp,
    )
    assert fallback_res["resolved_bundled"] is None
    assert fallback_res["count1"] == 4
    assert fallback_res["downloads_after_1"] == 0
    assert fallback_res["tiktoken_env_present_after_1"] is False

    # Case C: broken symlink at bundled tiktoken-cache must never match; valid share wins.
    prefix_broken = tmp_path / "prefix-broken-symlink"
    prefix_broken.mkdir()
    (prefix_broken / "tiktoken-cache").symlink_to(tmp_path / "does-not-exist-dir")
    broken_share = prefix_broken / "share" / "tiktoken-cache"
    broken_share.mkdir(parents=True)
    shutil.copy2(real_bpe, broken_share / real_bpe.name)
    broken_res = _run_isolated_offline_counter(env_updates={}, sys_prefix=prefix_broken)
    assert broken_res["resolved_bundled"] == str(broken_share.resolve())
    assert broken_res["count1"] == 4
    assert broken_res["downloads_after_1"] == 0


def test_real_tiktoken_harbor_staging_end_to_end_receiver_with_incomplete_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    real_bpe = _require_real_o200k_base_file()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    # Portable python has non-empty incomplete primary tiktoken-cache; valid BPE lives externally.
    py_src = _make_fake_portable_python(tmp_path / "src-py", with_tiktoken=True)
    (py_src / "tiktoken-cache").mkdir()
    (py_src / "tiktoken-cache" / "other.bin").write_bytes(b"wrong-encoding")
    ext_cache = tmp_path / "host-ext-cache"
    ext_cache.mkdir()
    shutil.copy2(real_bpe, ext_cache / real_bpe.name)

    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_src))
    monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(ext_cache))

    remote_root = tmp_path / "container-fs"
    env = _FakeUploadEnv(remote_root)
    staged_dir = asyncio.run(stage_portable_python(env, _PYTHON, include_tiktoken_cache=True))
    assert staged_dir == f"{_PYTHON}/tiktoken-cache"

    agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
    agent._tiktoken_cache_dir = staged_dir
    worker_env = agent._worker_env(cwd="/app")
    assert worker_env["TIKTOKEN_CACHE_DIR"] == staged_dir

    remote_cache_path = remote_root / staged_dir.lstrip("/")
    res = _run_isolated_offline_counter(
        env_updates={"TIKTOKEN_CACHE_DIR": str(remote_cache_path)},
        sys_prefix=tmp_path / "empty-prefix",
    )
    assert res["count1"] == 4
    assert res["downloads_after_1"] == 0


@pytest.mark.parametrize("symlink_kind", ["dir_symlink", "file_symlink"])
def test_harbor_unix_archive_dereferences_external_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symlink_kind: str,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    real_bpe = _require_real_o200k_base_file()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    ext_dir = tmp_path / "external-host-cache"
    ext_dir.mkdir()
    shutil.copy2(real_bpe, ext_dir / real_bpe.name)

    py_src = _make_fake_portable_python(tmp_path / f"py-{symlink_kind}", with_tiktoken=True)
    if symlink_kind == "dir_symlink":
        (py_src / "tiktoken-cache").symlink_to(ext_dir)
    else:
        (py_src / "tiktoken-cache").mkdir()
        (py_src / "tiktoken-cache" / real_bpe.name).symlink_to(ext_dir / real_bpe.name)

    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_src))
    remote_root = tmp_path / f"container-{symlink_kind}"
    env = _make_harbor_unix_tar_env(remote_root)

    staged_dir = asyncio.run(stage_portable_python(env, _PYTHON, include_tiktoken_cache=True))
    assert staged_dir == f"{_PYTHON}/share/tiktoken-cache"

    # Remove the external host target to prove the container cache is self-contained.
    shutil.rmtree(ext_dir)

    agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
    agent._tiktoken_cache_dir = staged_dir
    worker_env = agent._worker_env(cwd="/app")
    assert worker_env["TIKTOKEN_CACHE_DIR"] == staged_dir

    remote_cache_path = remote_root / staged_dir.lstrip("/")
    assert not remote_cache_path.is_symlink()
    assert not (remote_cache_path / real_bpe.name).is_symlink()

    res = _run_isolated_offline_counter(
        env_updates={"TIKTOKEN_CACHE_DIR": str(remote_cache_path)},
        sys_prefix=tmp_path / "empty-prefix",
    )
    assert res["count1"] == 4
    assert res["downloads_after_1"] == 0


def test_harbor_unix_archive_avoids_non_directory_and_broken_symlink_collisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    real_bpe = _require_real_o200k_base_file()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    ext_dir = tmp_path / "external-host-cache"
    ext_dir.mkdir()
    shutil.copy2(real_bpe, ext_dir / real_bpe.name)

    # Occupy tiktoken-cache with a regular file and share with a regular file (or broken symlink).
    py_src = _make_fake_portable_python(tmp_path / "py-occupied", with_tiktoken=True)
    (py_src / "tiktoken-cache").write_text("file-occupying-cache-slot", encoding="utf-8")
    (py_src / "share").write_text("file-occupying-share-slot", encoding="utf-8")

    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_src))
    monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(ext_dir))

    remote_root = tmp_path / "container-occupied"
    env = _make_harbor_unix_tar_env(remote_root)
    staged_dir = asyncio.run(stage_portable_python(env, _PYTHON, include_tiktoken_cache=True))
    assert staged_dir == f"{_PYTHON}/.loopx-tiktoken-cache"

    # Also verify broken symlink at share/tiktoken-cache falls back to .loopx-tiktoken-cache.
    py_broken_share = _make_fake_portable_python(tmp_path / "py-broken-share", with_tiktoken=True)
    (py_broken_share / "tiktoken-cache").write_text("file-occupying-cache", encoding="utf-8")
    (py_broken_share / "share").mkdir()
    (py_broken_share / "share" / "tiktoken-cache").symlink_to(tmp_path / "missing-target")
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_broken_share))
    remote_broken = tmp_path / "container-broken-share"
    env_broken = _make_harbor_unix_tar_env(remote_broken)
    staged_broken = asyncio.run(
        stage_portable_python(env_broken, _PYTHON, include_tiktoken_cache=True)
    )
    assert staged_broken == f"{_PYTHON}/.loopx-tiktoken-cache"

    shutil.rmtree(ext_dir)
    agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
    agent._tiktoken_cache_dir = staged_dir
    assert agent._worker_env(cwd="/app")["TIKTOKEN_CACHE_DIR"] == staged_dir

    for root, sdir in ((remote_root, staged_dir), (remote_broken, staged_broken)):
        res = _run_isolated_offline_counter(
            env_updates={"TIKTOKEN_CACHE_DIR": str(root / sdir.lstrip("/"))},
            sys_prefix=tmp_path / "empty-prefix",
        )
        assert res["count1"] == 4
        assert res["downloads_after_1"] == 0


def test_nonroot_worker_permission_ordering_and_chmod_before_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    from harbor.environments.base import ExecResult
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    real_bpe = _require_real_o200k_base_file()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    ext_dir = tmp_path / "ext-0600"
    ext_dir.mkdir()
    bpe_0600 = ext_dir / real_bpe.name
    shutil.copy2(real_bpe, bpe_0600)
    bpe_0600.chmod(0o600)

    class _StrictNonRootEnv:
        def __init__(self, remote_root: Path, *, fail_chmod: bool = False) -> None:
            self.inner = _make_harbor_unix_tar_env(remote_root)
            self.remote_root = remote_root
            self.fail_chmod = fail_chmod
            self.root_owned_paths: set[Path] = set()
            self.root_exec_calls: list[str] = []
            self.worker_exec_calls: list[str] = []

        async def upload_dir(self, source_dir: Path, target_dir: str) -> None:
            await self.inner.upload_dir(source_dir, target_dir)
            base = self.inner._map_remote(target_dir)
            for item in [base, *base.rglob("*")]:
                if not item.is_symlink():
                    self.root_owned_paths.add(item)

        async def upload_file(self, source_path: Path, target_path: str) -> None:
            await self.inner.upload_file(source_path, target_path)
            dst = self.inner._map_remote(target_path)
            self.root_owned_paths.add(dst)

        async def exec(self, command: str, user: str | int | None = None, **_kwargs: object) -> ExecResult:
            if user == "root":
                self.root_exec_calls.append(command)
                if "chmod" in command:
                    if self.fail_chmod:
                        return ExecResult(stdout="", stderr="chmod failed", return_code=1)
                    res = await self.inner.exec(command)
                    if res.return_code == 0:
                        # chmod -R a+rX makes staged tree readable by non-root worker.
                        self.root_owned_paths.clear()
                    return res
                res = await self.inner.exec(command)
                if res.return_code == 0 and command.startswith("mkdir -p "):
                    target_path = self.inner._map_remote(_PYTHON)
                    for item in target_path.rglob("*"):
                        if not item.is_symlink():
                            self.root_owned_paths.add(item)
                return res

            self.worker_exec_calls.append(command)
            # Non-root worker cannot read root-owned 0600 files or mkdir under root 0755 dirs.
            if command.startswith("mkdir -p "):
                return ExecResult(stdout="", stderr="Permission denied", return_code=1)
            for restricted in self.root_owned_paths:
                if restricted.is_file() and (restricted.stat().st_mode & 0o004) == 0:
                    return ExecResult(stdout="", stderr="Permission denied (0600)", return_code=1)
            return await self.inner.exec(command)

    # 1) Non-root with root:root 0755 share + 0600 external BPE (tiktoken-cache is external symlink).
    py_share = _make_fake_portable_python(tmp_path / "py-share-0755", with_tiktoken=True)
    (py_share / "tiktoken-cache").symlink_to(ext_dir)
    (py_share / "share").mkdir(mode=0o755)
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_share))
    monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(ext_dir))

    env_ok = _StrictNonRootEnv(tmp_path / "remote-nonroot-share")
    staged_dir = asyncio.run(stage_portable_python(env_ok, _PYTHON, include_tiktoken_cache=True))
    assert staged_dir == f"{_PYTHON}/share/tiktoken-cache"
    assert any(cmd.startswith("mkdir -p ") for cmd in env_ok.root_exec_calls)
    assert any("chmod -R a+rX" in cmd for cmd in env_ok.root_exec_calls)
    assert any("test -r" in cmd for cmd in env_ok.worker_exec_calls)

    # 2) Non-root with occupied tiktoken-cache & share -> .loopx-tiktoken-cache + 0600 external BPE.
    py_alt = _make_fake_portable_python(tmp_path / "py-alt-0600", with_tiktoken=True)
    (py_alt / "tiktoken-cache").write_text("file-slot", encoding="utf-8")
    (py_alt / "share").write_text("file-slot", encoding="utf-8")
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_alt))
    env_alt = _StrictNonRootEnv(tmp_path / "remote-nonroot-alt")
    staged_alt = asyncio.run(stage_portable_python(env_alt, _PYTHON, include_tiktoken_cache=True))
    assert staged_alt == f"{_PYTHON}/.loopx-tiktoken-cache"

    # 3) If chmod fails, worker cannot read 0600 file -> returns None and omits TIKTOKEN_CACHE_DIR.
    env_fail = _StrictNonRootEnv(tmp_path / "remote-nonroot-fail", fail_chmod=True)
    assert asyncio.run(stage_portable_python(env_fail, _PYTHON, include_tiktoken_cache=True)) is None

    shutil.rmtree(ext_dir)
    agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
    agent._tiktoken_cache_dir = staged_alt
    assert agent._worker_env(cwd="/app")["TIKTOKEN_CACHE_DIR"] == staged_alt
    res = _run_isolated_offline_counter(
        env_updates={"TIKTOKEN_CACHE_DIR": str(tmp_path / "remote-nonroot-alt" / staged_alt.lstrip("/"))},
        sys_prefix=tmp_path / "empty-prefix",
    )
    assert res["count1"] == 4
    assert res["downloads_after_1"] == 0


def test_real_docker_nonroot_and_root_unixops_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker_image = os.environ.get("LOOPX_TEST_DOCKER_NONROOT_IMAGE")
    if not docker_image or shutil.which("docker") is None:
        pytest.skip("Set LOOPX_TEST_DOCKER_NONROOT_IMAGE with docker CLI to run container test")

    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    import logging
    from types import SimpleNamespace
    from harbor.environments.base import ExecResult
    from harbor.environments.docker.docker_unix import UnixOps
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    real_bpe = _require_real_o200k_base_file()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    ext_dir = tmp_path / "ext-docker-0600"
    ext_dir.mkdir()
    bpe_0600 = ext_dir / real_bpe.name
    shutil.copy2(real_bpe, bpe_0600)
    bpe_0600.chmod(0o600)

    cid = subprocess.check_output(
        ["docker", "run", "-d", "--network", "none", "--entrypoint", "sleep", docker_image, "180"],
        text=True,
    ).strip()

    class _LiveDockerContainerEnv:
        def __init__(self, container_id: str) -> None:
            self.cid = container_id
            self.ops = UnixOps(SimpleNamespace(logger=logging.getLogger("test_docker_unix")))

        async def upload_dir(self, source_dir: Path, target_dir: str) -> None:
            subprocess.run(
                ["docker", "exec", "-u", "root", self.cid, "mkdir", "-p", target_dir],
                check=True,
            )
            tar_bytes = self.ops._tar_dir_contents(source_dir)
            subprocess.run(
                ["docker", "exec", "-i", "-u", "root", self.cid, "tar", "-xf", "-", "-C", target_dir],
                input=tar_bytes,
                check=True,
            )

        async def upload_file(self, source_path: Path, target_path: str) -> None:
            is_dir = (
                subprocess.run(
                    ["docker", "exec", "-u", "root", self.cid, "test", "-d", target_path],
                    check=False,
                ).returncode
                == 0
            )
            target_dir, target_name = self.ops._container_file_target(
                source_path, target_path, target_is_dir=is_dir
            )
            subprocess.run(
                ["docker", "exec", "-u", "root", self.cid, "mkdir", "-p", target_dir],
                check=True,
            )
            tar_bytes = self.ops._tar_file(source_path, target_name)
            subprocess.run(
                ["docker", "exec", "-i", "-u", "root", self.cid, "tar", "-xf", "-", "-C", target_dir],
                input=tar_bytes,
                check=True,
            )

        async def exec(
            self,
            command: str,
            user: str | int | None = None,
            env: dict[str, str] | None = None,
            **_kwargs: object,
        ) -> ExecResult:
            args = ["docker", "exec"]
            if user is not None:
                args.extend(["-u", str(user)])
            for k, v in (env or {}).items():
                args.extend(["-e", f"{k}={v}"])
            args.extend([self.cid, "bash", "-lc", command])
            proc = subprocess.run(args, capture_output=True, text=True)
            return ExecResult(
                stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode
            )

    try:
        docker_env = _LiveDockerContainerEnv(cid)
        subprocess.run(
            ["docker", "exec", "-u", "root", cid, "mkdir", "-p", _PYTHON],
            check=True,
        )
        py_share = _make_fake_portable_python(tmp_path / "docker-py-share", with_tiktoken=True)
        (py_share / "tiktoken-cache").symlink_to(ext_dir)
        (py_share / "share").mkdir(mode=0o755)
        monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_share))
        monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(ext_dir))

        staged_share = asyncio.run(
            stage_portable_python(docker_env, _PYTHON, include_tiktoken_cache=True)
        )
        assert staged_share == f"{_PYTHON}/share/tiktoken-cache"

        py_alt = _make_fake_portable_python(tmp_path / "docker-py-alt", with_tiktoken=True)
        (py_alt / "tiktoken-cache").write_text("file-slot", encoding="utf-8")
        (py_alt / "share").write_text("file-slot", encoding="utf-8")
        monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_alt))
        alt_python = "/tmp/edgebench-alt/python"
        subprocess.run(
            ["docker", "exec", "-u", "root", cid, "mkdir", "-p", alt_python],
            check=True,
        )
        staged_alt = asyncio.run(
            stage_portable_python(docker_env, alt_python, include_tiktoken_cache=True)
        )
        assert staged_alt == f"{alt_python}/.loopx-tiktoken-cache"

        import shlex

        agent = BenchmarkCodex(logs_dir=tmp_path / "logs", model_name="fixture")
        for sdir in (staged_share, staged_alt):
            agent._tiktoken_cache_dir = sdir
            worker_env = agent._worker_env(cwd="/app")
            assert worker_env["TIKTOKEN_CACHE_DIR"] == sdir
            verify_script = (
                "import hashlib, os; import tiktoken, tiktoken.load\n"
                "downloads = 0\n"
                "def _blk(url):\n"
                "    global downloads\n"
                "    downloads += 1\n"
                "    raise RuntimeError(url)\n"
                "tiktoken.load.read_file = _blk\n"
                f"data = open(os.path.join({sdir!r}, {real_bpe.name!r}), 'rb').read()\n"
                f"assert hashlib.sha256(data).hexdigest() == {_O200K_SHA256!r}\n"
                "enc = tiktoken.get_encoding('o200k_base')\n"
                "assert len(enc.encode_ordinary('hello offline fold world')) == 4\n"
                "assert downloads == 0\n"
                "print('OK uid=', os.getuid())\n"
            )
            # Non-root container default user (no -u root)
            nonroot_res = asyncio.run(
                docker_env.exec(f"python3 -c {shlex.quote(verify_script)}", env={"TIKTOKEN_CACHE_DIR": sdir})
            )
            assert nonroot_res.return_code == 0, nonroot_res
            assert "OK uid=" in (nonroot_res.stdout or "")
            assert "OK uid= 0" not in (nonroot_res.stdout or "")
            # Root user
            root_res = asyncio.run(
                docker_env.exec(f"python3 -c {shlex.quote(verify_script)}", user="root", env={"TIKTOKEN_CACHE_DIR": sdir})
            )
            assert root_res.return_code == 0, root_res
            assert "OK uid= 0" in (root_res.stdout or "")
    finally:
        subprocess.run(["docker", "rm", "-f", cid], check=False)


def test_epoch_prefetch_count_verifiable_tokens_configured_counter() -> None:
    tokens, meta = count_verifiable_tokens(
        "hello offline fold world",
        token_counter=lambda text: len(text.split()),
    ) or (None, None)
    assert tokens == 4
    assert isinstance(meta, dict)
    assert meta["encoding"] == "o200k_base"


def _find_or_prepare_real_bpe_file(encoding_name: str) -> Path | None:
    fname = tiktoken_cache_filename(encoding_name)
    expected_sha = _TIKTOKEN_ENCODING_CACHE_SPECS[encoding_name][1]
    search_dirs = [
        Path(tempfile.gettempdir()) / "data-gym-cache",
        Path.home() / ".cache" / "tiktoken",
        Path(sys.prefix) / "tiktoken-cache",
        Path(sys.prefix) / "share" / "tiktoken-cache",
    ]
    for env_key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        raw = os.environ.get(env_key)
        if raw:
            search_dirs.insert(0, Path(raw))
    for d in search_dirs:
        candidate = d / fname
        if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() == expected_sha:
            return candidate
    try:
        import tiktoken

        tiktoken.get_encoding(encoding_name)
    except Exception:
        return None
    for d in search_dirs:
        candidate = d / fname
        if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() == expected_sha:
            return candidate
    return None


def test_concurrent_bundled_o200k_and_default_cache_cl100k_isolation(tmp_path: Path) -> None:
    """Concurrent `o200k_base` (bundled) + `cl100k_base` (default cache) must never leak cache env."""
    o200k_bpe = _find_or_prepare_real_bpe_file("o200k_base")
    cl100k_bpe = _find_or_prepare_real_bpe_file("cl100k_base")
    if o200k_bpe is None or cl100k_bpe is None:
        pytest.skip("Real o200k_base and cl100k_base BPE files unavailable in test environment")

    fake_prefix = tmp_path / "fake-prefix"
    bundled_dir = fake_prefix / "tiktoken-cache"
    bundled_dir.mkdir(parents=True)
    shutil.copy2(o200k_bpe, bundled_dir / tiktoken_cache_filename("o200k_base"))

    fake_tmp = tmp_path / "fake-tmp"
    default_cache = fake_tmp / "data-gym-cache"
    default_cache.mkdir(parents=True)
    shutil.copy2(cl100k_bpe, default_cache / tiktoken_cache_filename("cl100k_base"))

    repo_root = Path(__file__).resolve().parents[2]
    probe = f"""
import os, sys, tempfile, threading
import tiktoken.load, tiktoken.registry
sys.path.insert(0, {str(repo_root)!r})
from loopx.control_plane.turn_driver import epoch_prefetch

sys.prefix = {str(fake_prefix)!r}
tempfile.tempdir = {str(fake_tmp)!r}
os.environ.pop("TIKTOKEN_CACHE_DIR", None)
os.environ.pop("DATA_GYM_CACHE_DIR", None)

downloads = []
orig_read_file = tiktoken.load.read_file
def _forbid_network(blobpath: str) -> bytes:
    if "://" in blobpath:
        downloads.append(blobpath)
        raise RuntimeError(f"network download forbidden: {{blobpath}}")
    return orig_read_file(blobpath)
tiktoken.load.read_file = _forbid_network

# Deterministically interleave bundled resolution with concurrent cl100k_base cache read
enter_o200k = threading.Event()
proceed_o200k = threading.Event()
orig_resolve = epoch_prefetch._resolve_bundled_tiktoken_cache_dir
def _synced_resolve(encoding_name: str = "o200k_base"):
    res = orig_resolve(encoding_name)
    if encoding_name == "o200k_base":
        enter_o200k.set()
        proceed_o200k.wait(timeout=5.0)
    return res
epoch_prefetch._resolve_bundled_tiktoken_cache_dir = _synced_resolve

results = {{}}
def run_o200k():
    tiktoken.registry.ENCODINGS.pop("o200k_base", None)
    epoch_prefetch._BUNDLED_ENCODING_CACHE.clear()
    results["o200k"] = epoch_prefetch.count_verifiable_tokens("hello offline fold world", encoding_name="o200k_base")

def run_cl100k():
    assert enter_o200k.wait(timeout=5.0)
    try:
        tiktoken.registry.ENCODINGS.pop("cl100k_base", None)
        results["cl100k"] = epoch_prefetch.count_verifiable_tokens("hello offline fold world", encoding_name="cl100k_base")
        results["env_during_o200k"] = os.environ.get("TIKTOKEN_CACHE_DIR")
    finally:
        proceed_o200k.set()

t1 = threading.Thread(target=run_o200k)
t2 = threading.Thread(target=run_cl100k)
t1.start()
t2.start()
t1.join(timeout=10.0)
t2.join(timeout=10.0)

assert downloads == [], f"unexpected downloads: {{downloads}}"
assert results["env_during_o200k"] is None
assert results["o200k"] is not None and results["o200k"][0] == 4
assert results["cl100k"] is not None and results["cl100k"][0] == 4

# Explicit empty string still disables caching and fails closed without network
os.environ["TIKTOKEN_CACHE_DIR"] = ""
tiktoken.registry.ENCODINGS.clear()
disabled = epoch_prefetch.count_verifiable_tokens("hello offline fold world", encoding_name="o200k_base")
assert disabled is None
assert len(downloads) == 1
print("CONCURRENT_ISOLATION_OK")
"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"}
    }
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "CONCURRENT_ISOLATION_OK" in proc.stdout
