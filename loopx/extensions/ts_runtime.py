"""Long-lived TypeScript extension runtime IPC and artifact identity helpers.

This module lives purely inside ``loopx.extensions`` (with zero imports of
``loopx.control_plane``) so manifest-driven hook adapters, presentation view
validators, and TypeScript capability/provider modules can execute over a
persistent pooled Node.js TypeScript worker without cold-starting a new Node
process on every call or coupling ``hook_adapters`` to the control-plane kernel.
"""

from __future__ import annotations

import atexit
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import re
import shutil
import subprocess
import sys
import threading
from typing import Any

TS_CALLABLE_PREFIX = "ts:"
MINIMUM_TS_NODE_VERSION = (24, 21, 0)
MAX_TS_IPC_BYTES = 1_000_000
_LINUX_X86_MACHINES = frozenset({"x86_64", "amd64"})
_LINUX_X86_TYPESCRIPT_V8_FLAGS = (
    "--liftoff-only",
    "--no-wasm-tier-up",
    "--no-wasm-dynamic-tiering",
)

_JS_EXPORT_NAME_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_TS_MODULE_SPECIFIER_RE = re.compile(r"^[A-Za-z0-9@_.-][A-Za-z0-9@/_.-]{0,239}$")
_RELATIVE_TS_IMPORT_RE = re.compile(
    r"""(?:import|export)\s+(?:[^"']*?\s+from\s+)?["'](\.\.?/[^"']+\.(?:ts|mts))["']"""
    r"""|import\(\s*["'](\.\.?/[^"']+\.(?:ts|mts))["']\s*\)"""
)


class TsExtensionRuntimeUnavailableError(RuntimeError):
    """Node.js >= 24.21.0 or the requested TypeScript module is unavailable."""


class TsExtensionInvocationError(RuntimeError):
    """A TypeScript extension callable raised an error during execution."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.error_message = message


@dataclass(frozen=True, slots=True)
class ResolvedTsModuleArtifact:
    """Verified filesystem path and transitive SHA-256 identity of a TS module."""

    module_path: Path
    allowed_root: Path
    tree_sha256: str


def is_typescript_callable_reference(value: object) -> bool:
    return isinstance(value, str) and value.strip().startswith(TS_CALLABLE_PREFIX)


def validate_typescript_module_specifier(value: str, *, context: str) -> str:
    """Validate a portable relative TypeScript module specifier."""

    specifier = value.strip()
    if (
        not specifier
        or "\x00" in specifier
        or "\\" in specifier
        or specifier.startswith(("/", "~"))
        or re.match(r"^[A-Za-z]:", specifier)
        or _TS_MODULE_SPECIFIER_RE.fullmatch(specifier) is None
    ):
        raise ValueError(
            f"{context} must be a bounded relative POSIX `.ts`/`.mts` module path"
        )
    parts = specifier.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{context} must not contain `.` or `..` path traversal")
    if not specifier.endswith((".ts", ".mts")):
        raise ValueError(f"{context} must reference a `.ts` or `.mts` source module")
    return specifier


def parse_typescript_callable_reference(
    value: str,
    *,
    context: str = "TypeScript callable reference",
) -> tuple[str, str]:
    """Parse ``ts:<relative-module.ts>:<exportName>`` into ``(module, export)``."""

    trimmed = value.strip()
    if not trimmed.startswith(TS_CALLABLE_PREFIX):
        raise ValueError(
            f"{context} must start with `{TS_CALLABLE_PREFIX}<module.ts>:<export>`"
        )
    remainder = trimmed[len(TS_CALLABLE_PREFIX) :]
    module_specifier, separator, export_name = remainder.rpartition(":")
    if not separator or not module_specifier or not export_name:
        raise ValueError(
            f"{context} must use `ts:<relative/module.ts>:<exportName>` syntax"
        )
    validated_module = validate_typescript_module_specifier(
        module_specifier,
        context=context,
    )
    if _JS_EXPORT_NAME_RE.fullmatch(export_name) is None:
        raise ValueError(f"{context} export `{export_name}` is not a valid identifier")
    return validated_module, export_name


def host_script_path() -> Path:
    return Path(__file__).resolve().with_name("ts_extension_host.ts")


def repository_search_roots() -> tuple[Path, ...]:
    """Return candidate roots for co-located monorepo and packaged TS modules."""

    extensions_dir = Path(__file__).resolve().parent
    package_root = extensions_dir.parent
    repo_candidate = package_root.parent
    roots: list[Path] = []
    if (repo_candidate / "packages").is_dir() or (repo_candidate / "loopx").is_dir():
        roots.append(repo_candidate)
    roots.append(package_root)
    roots.append(extensions_dir)
    deduped: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved not in deduped:
            deduped.append(resolved)
    return tuple(deduped)


def _compute_ts_module_tree_digest(entry_file: Path, allowed_root: Path) -> str:
    """Hash ``entry_file`` and all local relative ``.ts``/``.mts`` imports."""

    visited: dict[str, str] = {}
    pending = [entry_file]
    while pending:
        current = pending.pop()
        try:
            resolved = current.resolve(strict=True)
            resolved.relative_to(allowed_root)
            raw_bytes = resolved.read_bytes()
        except (OSError, ValueError) as exc:
            raise ValueError("TypeScript module import escapes allowed root") from exc
        rel_key = Path(os.path.relpath(resolved, entry_file.parent)).as_posix()
        if rel_key in visited:
            continue
        visited[rel_key] = hashlib.sha256(raw_bytes).hexdigest()
        try:
            source_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for match in _RELATIVE_TS_IMPORT_RE.finditer(source_text):
            rel_import = match.group(1) or match.group(2)
            if not rel_import:
                continue
            neighbor = (resolved.parent / rel_import).resolve()
            try:
                neighbor.relative_to(allowed_root)
            except ValueError as exc:
                raise ValueError(
                    "TypeScript relative import escapes extension boundary"
                ) from exc
            if neighbor.is_file():
                pending.append(neighbor)
    payload = {
        "schema_version": "loopx_ts_module_tree_identity_v0",
        "entry": entry_file.name,
        "files": dict(sorted(visited.items())),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def resolve_typescript_module_artifact(
    specifier: str,
    *,
    search_roots: Sequence[Path] = (),
) -> ResolvedTsModuleArtifact | None:
    """Resolve a portable OR pre-located TS module path within allowed roots."""

    raw = str(specifier or "").strip()
    if not raw or "\x00" in raw:
        return None
    candidate_path = Path(raw)
    roots = [
        *(root.expanduser().resolve() for root in search_roots if root is not None),
        *repository_search_roots(),
    ]
    deduped_roots: list[Path] = []
    for root in roots:
        if root not in deduped_roots:
            deduped_roots.append(root)

    if candidate_path.is_absolute():
        try:
            resolved = candidate_path.resolve(strict=True)
        except OSError:
            return None
        if not resolved.is_file() or not resolved.name.endswith((".ts", ".mts")):
            return None
        allowed = next(
            (root for root in deduped_roots if resolved.is_relative_to(root)),
            resolved.parent,
        )
        try:
            digest = _compute_ts_module_tree_digest(resolved, allowed)
        except ValueError:
            return None
        return ResolvedTsModuleArtifact(
            module_path=resolved,
            allowed_root=allowed,
            tree_sha256=digest,
        )

    try:
        normalized = validate_typescript_module_specifier(
            raw, context="TypeScript module"
        )
    except ValueError:
        return None

    for root in deduped_roots:
        try:
            resolved = (root / normalized).resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if not resolved.is_file():
            continue
        try:
            digest = _compute_ts_module_tree_digest(resolved, root)
        except ValueError:
            continue
        return ResolvedTsModuleArtifact(
            module_path=resolved,
            allowed_root=root,
            tree_sha256=digest,
        )
    return None


def derive_extension_root_from_ts_location(
    declared_ts_module: object,
    located_path: object,
) -> Path | None:
    """Recover the extension root directory from a portable ``ts_module`` and its located file."""

    if not isinstance(declared_ts_module, str) or not isinstance(located_path, str):
        return None
    declared = declared_ts_module.strip()
    located = located_path.strip()
    if not declared or not located or Path(declared).is_absolute():
        return None
    located_file = Path(located)
    if not located_file.is_absolute():
        return None
    parts = [part for part in declared.split("/") if part and part != "."]
    if not parts:
        return None
    root = located_file
    for _ in parts:
        parent = root.parent
        if parent == root:
            return None
        root = parent
    return root


def _node_typescript_flags() -> tuple[str, ...]:
    v8_flags = (
        _LINUX_X86_TYPESCRIPT_V8_FLAGS
        if sys.platform.lower().startswith("linux")
        and platform.machine().lower() in _LINUX_X86_MACHINES
        else ()
    )
    return (*v8_flags, "--experimental-strip-types", "--no-warnings")


@lru_cache(maxsize=16)
def _probe_node_binary(node_path: str) -> tuple[str, tuple[str, ...]] | None:
    """Verify Node.js >= 24.21.0 and return ``(resolved_node, ts_flags)``."""

    try:
        completed = subprocess.run(
            [node_path, "-p", "process.versions.node"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    version_text = completed.stdout.strip().split("-", 1)[0]
    parts = version_text.split(".")
    if len(parts) < 3 or not all(part.isdigit() for part in parts[:3]):
        return None
    version = (int(parts[0]), int(parts[1]), int(parts[2]))
    if version < MINIMUM_TS_NODE_VERSION:
        return None
    return node_path, _node_typescript_flags()


def resolve_node_typescript_runtime(
    path_env: str | None = None,
) -> tuple[Path, tuple[str, ...]] | None:
    """Locate an eligible Node.js >= 24.21.0 executable via ``LOOPX_NODE_BIN`` or ``PATH``."""

    configured = os.environ.get("LOOPX_NODE_BIN", "").strip(" \t") if path_env is None else ""
    found: str | None = None
    if configured:
        if "\x00" in configured or "\n" in configured or "\r" in configured:
            return None
        if os.path.sep in configured or (
            os.path.altsep is not None and os.path.altsep in configured
        ):
            found = configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
        elif not configured.startswith("-"):
            found = shutil.which(configured)
        if found is None:
            return None
    else:
        effective_path = os.environ.get("PATH", os.defpath) if path_env is None else path_env
        found = shutil.which("node", path=effective_path)
        if found is None and path_env is None:
            from sysconfig import get_path

            scripts_candidate = os.path.join(
                get_path("scripts"),
                "node.exe" if sys.platform == "win32" else "node",
            )
            if os.path.isfile(scripts_candidate) and os.access(scripts_candidate, os.X_OK):
                found = scripts_candidate
    if found is None:
        return None
    try:
        resolved = Path(found).resolve(strict=True)
    except OSError:
        return None
    probed = _probe_node_binary(str(resolved))
    if probed is None:
        return None
    return resolved, probed[1]


class _PersistentTsHostWorker:
    """Thread-safe persistent NDJSON stdio RPC worker for TS extension calls."""

    def __init__(self, node_bin: Path, ts_flags: tuple[str, ...], host_script: Path) -> None:
        self._node_bin = node_bin
        self._ts_flags = ts_flags
        self._host_script = host_script
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._reader_queue: queue.Queue[bytes | BaseException | None] | None = None
        self._loaded_module_digests: dict[str, str] = {}
        self._next_id = 1

    def _start_locked(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        self._close_locked()
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        proc = subprocess.Popen(
            [str(self._node_bin), *self._ts_flags, str(self._host_script), "--stdio-ipc"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        line_queue: queue.Queue[bytes | BaseException | None] = queue.Queue()

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        line_queue.put(None)
                        return
                    line_queue.put(line)
            except BaseException as exc:  # noqa: BLE001
                line_queue.put(exc)

        threading.Thread(
            target=_reader,
            name="loopx-ts-extension-ipc-reader",
            daemon=True,
        ).start()
        self._process = proc
        self._reader_queue = line_queue

    def _close_locked(self) -> None:
        proc = self._process
        self._process = None
        self._reader_queue = None
        self._loaded_module_digests.clear()
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def request(
        self,
        method: str,
        params: Mapping[str, object],
        *,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        with self._lock:
            module_path = params.get("modulePath")
            cache_key = params.get("cacheKey")
            if (
                isinstance(module_path, str)
                and module_path
                and isinstance(cache_key, str)
                and cache_key
            ):
                prior_digest = self._loaded_module_digests.get(module_path)
                if prior_digest is not None and prior_digest != cache_key:
                    # Recycle the persistent worker when a module's transitive TS
                    # import-tree SHA-256 changes so static ESM child imports reload cleanly.
                    self._close_locked()
            req_id = self._next_id
            self._next_id += 1
            encoded = json.dumps(
                {"id": req_id, "method": method, "params": dict(params)},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            if len(encoded) > MAX_TS_IPC_BYTES:
                raise ValueError("TypeScript extension request exceeds 1000000-byte limit")

            for attempt in range(2):
                self._start_locked()
                assert self._process is not None
                assert self._process.stdin is not None
                assert self._reader_queue is not None
                try:
                    self._process.stdin.write(encoded + b"\n")
                    self._process.stdin.flush()
                except BrokenPipeError:
                    self._close_locked()
                    if attempt == 0:
                        continue
                    raise TsExtensionRuntimeUnavailableError(
                        "TypeScript extension host closed pipe unexpectedly"
                    ) from None
                except OSError as exc:
                    self._close_locked()
                    raise TsExtensionRuntimeUnavailableError(
                        "TypeScript extension host write failed"
                    ) from exc

                try:
                    item = self._reader_queue.get(timeout=timeout_seconds)
                except queue.Empty as exc:
                    self._close_locked()
                    raise TimeoutError(
                        f"TypeScript extension host timed out after {timeout_seconds}s"
                    ) from exc

                if item is None or isinstance(item, BaseException):
                    self._close_locked()
                    if attempt == 0 and item is None:
                        continue
                    raise TsExtensionRuntimeUnavailableError(
                        "TypeScript extension host exited before replying"
                    )
                if len(item) > MAX_TS_IPC_BYTES:
                    self._close_locked()
                    raise ValueError(
                        "TypeScript extension response exceeds 1000000-byte limit"
                    )
                decoded = json.loads(item.decode("utf-8"))
                if not isinstance(decoded, dict) or decoded.get("id") != req_id:
                    self._close_locked()
                    raise RuntimeError("TypeScript extension host returned mismatched frame")
                if (
                    isinstance(module_path, str)
                    and module_path
                    and isinstance(cache_key, str)
                    and cache_key
                ):
                    self._loaded_module_digests[module_path] = cache_key
                return decoded

            raise TsExtensionRuntimeUnavailableError(
                "TypeScript extension host failed to start"
            )


_WORKERS_LOCK = threading.Lock()
_WORKERS: dict[tuple[str, str], _PersistentTsHostWorker] = {}


def _shutdown_all_workers() -> None:
    with _WORKERS_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(_shutdown_all_workers)


def call_ts_extension_host(
    method: str,
    params: Mapping[str, object],
    *,
    timeout_seconds: float = 30.0,
    path_env: str | None = None,
) -> dict[str, Any]:
    """Send one RPC request to the pooled persistent Node TypeScript host."""

    resolved_node = resolve_node_typescript_runtime(path_env=path_env)
    if resolved_node is None:
        raise TsExtensionRuntimeUnavailableError(
            "Node.js >= 24.21.0 is required for TypeScript extension providers"
        )
    node_bin, ts_flags = resolved_node
    host_script = host_script_path()
    if not host_script.is_file():
        raise TsExtensionRuntimeUnavailableError(
            "TypeScript extension host script is missing"
        )
    key = (str(node_bin), str(host_script))
    with _WORKERS_LOCK:
        worker = _WORKERS.get(key)
        if worker is None:
            worker = _PersistentTsHostWorker(node_bin, ts_flags, host_script)
            _WORKERS[key] = worker
    return worker.request(method, params, timeout_seconds=timeout_seconds)


def invoke_ts_module_export(
    specifier: str,
    export_name: str,
    payload: object,
    *,
    search_roots: Sequence[Path] = (),
    timeout_seconds: float = 30.0,
) -> Any:
    """Resolve a TS module, verify its boundary, and invoke ``export_name(payload)``."""

    artifact = resolve_typescript_module_artifact(specifier, search_roots=search_roots)
    if artifact is None:
        raise TsExtensionRuntimeUnavailableError(
            f"TypeScript module `{specifier}` is unavailable"
        )
    response = call_ts_extension_host(
        "invoke",
        {
            "modulePath": str(artifact.module_path),
            "exportName": export_name,
            "cacheKey": artifact.tree_sha256,
            "payload": payload,
        },
        timeout_seconds=timeout_seconds,
    )
    if response.get("ok") is True:
        return response.get("result")
    raise TsExtensionInvocationError(
        str(response.get("error_type") or "Error"),
        str(response.get("error") or "TypeScript extension invocation failed"),
    )


__all__ = [
    "MAX_TS_IPC_BYTES",
    "MINIMUM_TS_NODE_VERSION",
    "ResolvedTsModuleArtifact",
    "TS_CALLABLE_PREFIX",
    "TsExtensionInvocationError",
    "TsExtensionRuntimeUnavailableError",
    "call_ts_extension_host",
    "derive_extension_root_from_ts_location",
    "host_script_path",
    "invoke_ts_module_export",
    "is_typescript_callable_reference",
    "parse_typescript_callable_reference",
    "repository_search_roots",
    "resolve_node_typescript_runtime",
    "resolve_typescript_module_artifact",
    "validate_typescript_module_specifier",
]
