"""Offline Codex staging shared by Harbor benchmark adapters."""

import os
import shlex
from pathlib import Path

from harbor.agents.installed.codex import Codex
from harbor.environments.base import BaseEnvironment

from loopx.control_plane.turn_driver.epoch_prefetch import (
    DEFAULT_TOKENIZER_ENCODING,
    is_valid_tiktoken_cache_dir,
    tiktoken_cache_filename,
)

_DEFAULT_OFFLINE_DIR = str(
    Path(__file__).resolve().parents[1] / "swe-marathon" / "codex"
)

_STAGE_DIR = "/tmp/codex-offline"
# Codex only offers its full tool surface (web_search, apply_patch, update_plan,
# write_stdin) to slugs in its model catalog. Gateway aliases such as
# gpt-5.6-sol are unknown to the shipped binary, so a catalog file must be
# staged next to the offline binary and referenced via model_catalog_json.
MODEL_CATALOG_REMOTE = "/usr/local/share/codex/model-catalog.json"

_RETRY_FLAGS = (
    "-c model_providers.harbor.name=harbor"
    " -c model_providers.harbor.request_max_retries=8"
    " -c model_providers.harbor.stream_max_retries=8"
    " -c model_providers.harbor.stream_idle_timeout_ms=300000"
)


def portable_python_has_tiktoken(portable_python: Path) -> bool:
    """Return True if the staged portable Python distribution includes tiktoken."""
    lib_dir = portable_python / "lib"
    if not lib_dir.is_dir():
        return False
    return any(lib_dir.glob("python*/site-packages/tiktoken/__init__.py"))


def resolve_tiktoken_cache_dir(
    portable_python: Path | None = None,
    *,
    encoding_name: str = DEFAULT_TOKENIZER_ENCODING,
) -> Path | None:
    """Locate an offline tiktoken BPE cache dir with hash-verified `encoding_name`."""
    tiktoken_cache_filename(encoding_name)
    candidates: list[Path] = []
    if portable_python is not None:
        candidates.extend(
            [
                portable_python / "tiktoken-cache",
                portable_python / "share" / "tiktoken-cache",
            ]
        )
    for env_key in ("LOOPX_TIKTOKEN_CACHE_DIR", "TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        raw = os.environ.get(env_key)
        if raw:
            candidates.append(Path(raw))
    candidates.append(Path("/tmp/data-gym-cache"))
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            if is_valid_tiktoken_cache_dir(resolved, encoding_name=encoding_name):
                return resolved
        except OSError:
            continue
    return None


def verify_portable_python_tokenizer(
    portable_python: Path,
    *,
    encoding_name: str = DEFAULT_TOKENIZER_ENCODING,
) -> Path:
    """Ensure offline portable Python has both `tiktoken` and cached `encoding_name`."""
    resolved = portable_python.resolve()
    if not portable_python_has_tiktoken(resolved):
        raise RuntimeError(
            f"Portable Python at {resolved} lacks tiktoken; install tiktoken into its "
            "site-packages for offline token metering."
        )
    cache_dir = resolve_tiktoken_cache_dir(resolved, encoding_name=encoding_name)
    if cache_dir is None:
        raise RuntimeError(
            f"Offline tiktoken cache for {encoding_name} is missing under {resolved}/tiktoken-cache "
            "or TIKTOKEN_CACHE_DIR / LOOPX_TIKTOKEN_CACHE_DIR."
        )
    return cache_dir


def _is_archive_self_contained_cache(
    source: Path,
    cache_rel: Path,
    encoding_name: str,
) -> bool:
    """Return True if `source / cache_rel` and its BPE file have zero symlinks."""
    cur = source
    for part in cache_rel.parts:
        cur = cur / part
        if cur.is_symlink() or not cur.is_dir():
            return False
    target_file = cur / tiktoken_cache_filename(encoding_name)
    if target_file.is_symlink() or not target_file.is_file():
        return False
    return is_valid_tiktoken_cache_dir(cur, encoding_name=encoding_name)


def _is_clean_target_rel(source: Path, rel: Path, target_name: str) -> bool:
    """Return True if every step of `rel` and `<rel>/<target_name>` avoids files/symlinks."""
    cur = source
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return False
        if cur.exists() and not cur.is_dir():
            return False
    target = cur / target_name
    return not target.is_symlink() and not target.exists()


def _clean_cache_candidates(source: Path, target_name: str):
    """Yield non-symlink, non-file-occupied relative dirs under `source` in priority order."""
    candidates = [
        Path("tiktoken-cache"),
        Path("share") / "tiktoken-cache",
        Path(".loopx-tiktoken-cache"),
        *(Path(f".loopx-tiktoken-cache-{idx}") for idx in range(1, 32)),
    ]
    for candidate in candidates:
        if _is_clean_target_rel(source, candidate, target_name):
            yield candidate


async def _exec_as_installer(environment: BaseEnvironment, command: str):
    """Run an installer-level command with `user='root'` when supported by the environment."""
    try:
        return await environment.exec(command, user="root")
    except TypeError:
        return await environment.exec(command)


async def stage_portable_python(
    environment: BaseEnvironment,
    destination: str,
    *,
    include_tiktoken_cache: bool = False,
    encoding_name: str = DEFAULT_TOKENIZER_ENCODING,
) -> str | None:
    """Stage the configured runner interpreter without using the task PATH.

    When `include_tiktoken_cache` is True, verifies `tiktoken` availability plus a
    hash-verified BPE cache for `encoding_name`, transfers a dereferenced regular file
    into a conflict-free directory when the archive is not already self-contained,
    normalizes `a+rX` permissions as the installer before checking readability as the
    default worker user, and returns the verified remote cache path (or None).
    """
    source = Path(os.environ["LOOPX_PORTABLE_PYTHON"]).resolve()
    await environment.upload_dir(source, destination)
    if not include_tiktoken_cache:
        return None
    try:
        cache_dir = verify_portable_python_tokenizer(source, encoding_name=encoding_name)
    except RuntimeError:
        return None

    target_name = tiktoken_cache_filename(encoding_name)
    remote_cache_dir: str | None = None
    for self_contained_rel in (Path("tiktoken-cache"), Path("share") / "tiktoken-cache"):
        if _is_archive_self_contained_cache(source, self_contained_rel, encoding_name):
            remote_cache_dir = f"{destination}/{self_contained_rel.as_posix()}"
            break

    if remote_cache_dir is None:
        resolved_source_file = (cache_dir / target_name).resolve()
        if resolved_source_file.is_symlink() or not resolved_source_file.is_file():
            return None
        for clean_rel in _clean_cache_candidates(source, target_name):
            candidate_dir = f"{destination}/{clean_rel.as_posix()}"
            mkdir_res = await _exec_as_installer(
                environment, f"mkdir -p {shlex.quote(candidate_dir)}"
            )
            if getattr(mkdir_res, "return_code", 0) == 0:
                remote_cache_dir = candidate_dir
                break
        if remote_cache_dir is None:
            return None
        await environment.upload_file(resolved_source_file, f"{remote_cache_dir}/{target_name}")

    remote_target = f"{remote_cache_dir}/{target_name}"
    chmod_res = await _exec_as_installer(
        environment,
        f"chmod -R a+rX {shlex.quote(destination)} && chmod a+r {shlex.quote(remote_target)}",
    )
    if getattr(chmod_res, "return_code", 0) != 0:
        return None

    check_res = await environment.exec(
        f"test -d {shlex.quote(remote_cache_dir)} "
        f"&& test -x {shlex.quote(remote_cache_dir)} "
        f"&& test -f {shlex.quote(remote_target)} "
        f"&& test -r {shlex.quote(remote_target)} "
        f"&& test -s {shlex.quote(remote_target)} "
        f"&& cat {shlex.quote(remote_target)} >/dev/null"
    )
    if getattr(check_res, "return_code", 0) != 0:
        return None
    return remote_cache_dir


class CodexOffline(Codex):
    def __init__(self, *args, goals="false", web_search="disabled", **kwargs):
        if str(goals) not in {"true", "false"}:
            raise ValueError("goals must be true or false")
        if web_search not in {"disabled", "cached", "live"}:
            raise ValueError("unsupported web_search setting")
        self._goals = str(goals)
        self._web_search = web_search
        self._model_catalog_staged = False
        self._model_catalog_source: Path | None = None
        super().__init__(*args, **kwargs)

    @staticmethod
    def name() -> str:
        return "codex-offline"

    def version(self) -> str | None:
        return self._version or "offline"

    def get_version_command(self) -> str | None:
        return "/usr/local/bin/codex --version"

    def build_cli_flags(self) -> str:
        flags = super().build_cli_flags()
        return (
            f"{flags} -c features.goals={self._goals}"
            f' -c web_search="{self._web_search}" {_RETRY_FLAGS}'
        ).strip()

    async def install(self, environment: BaseEnvironment) -> None:
        offline_dir = Path(os.environ.get("CODEX_OFFLINE_DIR", _DEFAULT_OFFLINE_DIR))
        codex_bin = (offline_dir / "codex").resolve()
        rg_bin = (offline_dir / "rg").resolve()
        sidecar_bin = (offline_dir / "codex-code-mode-host").resolve()
        bwrap_bin = offline_dir / "codex-resources" / "bwrap"
        catalog = offline_dir / "model-catalog.json"
        if not codex_bin.is_file():
            raise FileNotFoundError(
                f"离线 codex 二进制不存在: {codex_bin}。"
                " 用 stage_codex_offline.sh 从宿主机的 @openai/codex 包里取出来。"
            )
        if not sidecar_bin.is_file():
            raise FileNotFoundError(
                f"codex-code-mode-host 不存在: {sidecar_bin}。"
                " 重跑 stage_codex_offline.sh —— 旧版脚本只抠 codex 和 rg，"
                " 缺 sidecar 会让容器里的工具面静默全废。"
            )

        await self.exec_as_root(environment, command=f"mkdir -p {_STAGE_DIR}")

        await environment.upload_file(codex_bin, f"{_STAGE_DIR}/codex")
        await environment.upload_file(sidecar_bin, f"{_STAGE_DIR}/codex-code-mode-host")
        if rg_bin.is_file():
            await environment.upload_file(rg_bin, f"{_STAGE_DIR}/rg")
        if bwrap_bin.is_file():
            await environment.upload_file(bwrap_bin, f"{_STAGE_DIR}/bwrap")
        if catalog.is_file():
            await environment.upload_file(catalog, f"{_STAGE_DIR}/model-catalog.json")
            self._model_catalog_staged = True
            self._model_catalog_source = catalog.resolve()

        await self.exec_as_root(
            environment,
            command=(
                "set -eu; "
                f"install -m 0755 {_STAGE_DIR}/codex /usr/local/bin/codex; "
                f"install -m 0755 {_STAGE_DIR}/codex-code-mode-host "
                "  /usr/local/bin/codex-code-mode-host; "
                f"if [ -f {_STAGE_DIR}/rg ]; then "
                f"  install -m 0755 {_STAGE_DIR}/rg /usr/local/bin/rg; "
                "fi; "
                f"if [ -f {_STAGE_DIR}/bwrap ]; then "
                f"  install -m 0755 {_STAGE_DIR}/bwrap /usr/local/bin/bwrap; "
                "fi; "
                f"if [ -f {_STAGE_DIR}/model-catalog.json ]; then "
                f"  install -D -m 0644 {_STAGE_DIR}/model-catalog.json {MODEL_CATALOG_REMOTE}; "
                "fi; "
                f"rm -rf {_STAGE_DIR}; "
                "mkdir -p /logs/agent; "
                f"chown {shlex.quote(str(environment.default_user or 'root'))} /logs/agent; "
                "{ /usr/local/bin/codex --version; "
                "  md5sum /usr/local/bin/codex /usr/local/bin/codex-code-mode-host; "
                f"  [ -f {MODEL_CATALOG_REMOTE} ] && md5sum {MODEL_CATALOG_REMOTE} || echo 'model-catalog: none'; "
                "} > /logs/agent/codex_version.txt 2>&1; "
                "cat /logs/agent/codex_version.txt"
            ),
        )

        self.logger.info(
            f"codex 离线安装完成（来源 {offline_dir}，含 code-mode sidecar，"
            f"model catalog {'已装' if self._model_catalog_staged else '无'}）"
        )
