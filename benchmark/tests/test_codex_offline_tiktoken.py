"""Tests for offline tiktoken staging, preflight verification, and bundled cache discovery."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.epoch_prefetch import (
    _resolve_bundled_tiktoken_cache_dir,
    count_verifiable_tokens,
)


def _import_codex_offline():
    pytest.importorskip("harbor")
    from benchmark.runtime.codex_offline import (
        portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        stage_portable_python,
        tiktoken_cache_filename,
        verify_portable_python_tokenizer,
    )

    return (
        portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        stage_portable_python,
        tiktoken_cache_filename,
        verify_portable_python_tokenizer,
    )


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
    def __init__(self) -> None:
        self.uploads: list[tuple[Path, str]] = []

    async def upload_dir(self, source_dir: Path, target_dir: str) -> None:
        self.uploads.append((Path(source_dir), target_dir))


def test_tiktoken_cache_filename_and_portable_python_has_tiktoken(tmp_path: Path) -> None:
    (
        portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        _stage_portable_python,
        tiktoken_cache_filename,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    o200k = tiktoken_cache_filename("o200k_base")
    cl100k = tiktoken_cache_filename("cl100k_base")
    assert len(o200k) == 40
    assert int(o200k, 16) >= 0
    assert o200k != cl100k

    with_pkg = _make_fake_portable_python(tmp_path / "with", with_tiktoken=True)
    without_pkg = _make_fake_portable_python(tmp_path / "without", with_tiktoken=False)
    assert portable_python_has_tiktoken(with_pkg) is True
    assert portable_python_has_tiktoken(without_pkg) is False
    assert portable_python_has_tiktoken(tmp_path / "missing") is False


def test_resolve_and_verify_portable_python_tokenizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        resolve_tiktoken_cache_dir,
        _stage_portable_python,
        tiktoken_cache_filename,
        verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    py_root = _make_fake_portable_python(tmp_path / "dist", with_tiktoken=False)
    with pytest.raises(RuntimeError, match="lacks tiktoken"):
        verify_portable_python_tokenizer(py_root)

    py_root = _make_fake_portable_python(tmp_path / "dist-ok", with_tiktoken=True)
    external_cache = tmp_path / "external-cache"
    external_cache.mkdir()
    (external_cache / tiktoken_cache_filename("o200k_base")).write_text("bpe", encoding="utf-8")
    monkeypatch.setenv("LOOPX_TIKTOKEN_CACHE_DIR", str(external_cache))
    assert resolve_tiktoken_cache_dir(py_root) == external_cache.resolve()
    assert verify_portable_python_tokenizer(py_root) == external_cache.resolve()

    bundled_cache = py_root / "tiktoken-cache"
    bundled_cache.mkdir()
    (bundled_cache / tiktoken_cache_filename("o200k_base")).write_text("bpe", encoding="utf-8")
    assert resolve_tiktoken_cache_dir(py_root) == bundled_cache.resolve()

    monkeypatch.delenv("LOOPX_TIKTOKEN_CACHE_DIR", raising=False)
    missing_py = _make_fake_portable_python(tmp_path / "dist-nocache", with_tiktoken=True)
    monkeypatch.setattr(
        "benchmark.runtime.codex_offline.Path",
        lambda p: (tmp_path / "no-tmp-cache") if p == "/tmp/data-gym-cache" else Path(p),
    )
    with pytest.raises(RuntimeError, match="Offline tiktoken cache"):
        verify_portable_python_tokenizer(missing_py)


def test_stage_portable_python_uploads_bundled_or_fallback_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        _portable_python_has_tiktoken,
        _resolve_tiktoken_cache_dir,
        stage_portable_python,
        tiktoken_cache_filename,
        _verify_portable_python_tokenizer,
    ) = _import_codex_offline()
    for key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        monkeypatch.delenv(key, raising=False)

    py_bundled = _make_fake_portable_python(tmp_path / "bundled", with_tiktoken=True)
    (py_bundled / "tiktoken-cache").mkdir()
    (py_bundled / "tiktoken-cache" / tiktoken_cache_filename("o200k_base")).write_text(
        "bpe", encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_bundled))
    env1 = _FakeUploadEnv()
    assert asyncio.run(stage_portable_python(env1, "/opt/python")) is True
    assert env1.uploads == [(py_bundled.resolve(), "/opt/python")]

    py_plain = _make_fake_portable_python(tmp_path / "plain", with_tiktoken=True)
    fallback = tmp_path / "fallback-cache"
    fallback.mkdir()
    (fallback / tiktoken_cache_filename("o200k_base")).write_text("bpe", encoding="utf-8")
    monkeypatch.setenv("LOOPX_PORTABLE_PYTHON", str(py_plain))
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(fallback))
    env2 = _FakeUploadEnv()
    assert asyncio.run(stage_portable_python(env2, "/opt/python")) is True
    assert env2.uploads == [
        (py_plain.resolve(), "/opt/python"),
        (fallback.resolve(), "/opt/python/tiktoken-cache"),
    ]


def test_benchmark_codex_worker_env_exports_tiktoken_cache_dir_when_staged(
    tmp_path: Path,
) -> None:
    pytest.importorskip("harbor")
    from benchmark.runtime.harbor import BenchmarkCodex, _PYTHON

    agent = BenchmarkCodex(logs_dir=tmp_path, model_name="fixture")
    env_without = agent._worker_env(cwd="/app")
    assert "TIKTOKEN_CACHE_DIR" not in env_without

    agent._tiktoken_cache_staged = True
    env_with = agent._worker_env(cwd="/app")
    assert env_with["TIKTOKEN_CACHE_DIR"] == f"{_PYTHON}/tiktoken-cache"


def test_epoch_prefetch_resolves_bundled_tiktoken_cache_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TIKTOKEN_CACHE_DIR", raising=False)
    monkeypatch.delenv("DATA_GYM_CACHE_DIR", raising=False)

    prefix_direct = tmp_path / "prefix-direct"
    cache_direct = prefix_direct / "tiktoken-cache"
    cache_direct.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(prefix_direct))
    assert _resolve_bundled_tiktoken_cache_dir() is None
    (cache_direct / "bpe.tiktoken").write_text("bpe", encoding="utf-8")
    assert _resolve_bundled_tiktoken_cache_dir() == cache_direct.resolve()

    prefix_share = tmp_path / "prefix-share"
    cache_share = prefix_share / "share" / "tiktoken-cache"
    cache_share.mkdir(parents=True)
    (cache_share / "bpe.tiktoken").write_text("bpe", encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix_share))
    assert _resolve_bundled_tiktoken_cache_dir() == cache_share.resolve()

    tokens, meta = count_verifiable_tokens(
        "hello offline fold world",
        token_counter=lambda text: len(text.split()),
    ) or (None, None)
    assert tokens == 4
    assert isinstance(meta, dict)
    assert meta["encoding"] == "o200k_base"
