"""Codex process/file adapter for the typed benchmark trajectory observer.

No solver state, score authority, scheduler or Explore writer is used here.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator

from ...control_plane.effect_runtime import effect_runtime_result
from ...control_plane.runtime.file_paths import (
    open_binary_read_sharing_delete,
    windows_extended_path,
)
from ...control_plane.runtime.private_permissions import protect_private_path
from ..native_chat.codex_context import shared_chatgpt_transport
from .benchmark_regular_file_io import (
    atomic_write_regular_bytes,
    open_exclusive_regular_write,
    open_regular_binary_read,
    open_regular_text_read,
    open_regular_text_write_truncate,
    read_regular_bytes,
    read_regular_json,
    read_regular_text,
    reject_symlink_or_non_regular_if_exists,
)

# Windows CreateProcessW rejects \\?\ extended-length prefixes in lpCurrentDirectory
# and fails with WinError 267 when cwd exceeds Win32 directory limits without OS
# long-path opt-in. Win32 path limits are measured in UTF-16 code units (WCHAR);
# keep conservative margins below 248 (dir) and 260 (file).
_WINDOWS_MAX_CWD_CHARS = 240
_WINDOWS_MAX_FILE_PATH_CHARS = 250


def _windows_utf16_len(path_text: str) -> int:
    """Measure Win32 UTF-16 code-unit length (surrogate pairs count as 2)."""
    return len(path_text.encode("utf-16-le", errors="surrogatepass")) // 2


def _windows_plain_path(path: Path) -> str:
    text = str(path)
    if text[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + text[8:]
    if text.startswith("\\\\?\\"):
        return text[4:]
    return text


def _terminate_process(process: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _replace_with_windows_retry(temporary: Path, target: Path) -> None:
    src = windows_extended_path(temporary)
    dst = windows_extended_path(target)
    deadline = time.monotonic() + 0.5
    while True:
        try:
            src.replace(dst)
            return
        except OSError as error:
            remaining = deadline - time.monotonic()
            if (
                os.name != "nt"
                or getattr(error, "winerror", None) != 5
                or remaining <= 0
            ):
                raise
            time.sleep(min(0.05, remaining))


def _write_bytes(path: Path, data: bytes) -> None:
    target = windows_extended_path(path)
    atomic_write_regular_bytes(
        target,
        data,
        mode=0o600,
        reject_existing_symlink=True,
        fsync_directory=True,
        replace_fn=_replace_with_windows_retry,
    )


@dataclass(frozen=True)
class _ProviderProcessPaths:
    cwd: Path
    schema_path: Path
    output_path: Path
    staged: bool = False


@contextmanager
def _provider_process_paths(
    directory: Path,
    *,
    platform_name: str | None = None,
    max_cwd_chars: int = _WINDOWS_MAX_CWD_CHARS,
    max_file_chars: int = _WINDOWS_MAX_FILE_PATH_CHARS,
) -> Iterator[_ProviderProcessPaths]:
    r"""Provide process-safe cwd/schema/output paths without shortening stored hashes.

    On POSIX, the child runs directly in the job directory. On Windows,
    CreateProcessW cannot use \\?\-prefixed or over-limit working directories,
    so short directories strip the extended prefix while long source-scoped job
    directories stage only the schema/output exchange in a short private temp
    directory and sync raw output bytes back into the canonical directory.
    """
    active_os = os.name if platform_name is None else platform_name
    extended_dir = windows_extended_path(directory)
    if active_os != "nt":
        yield _ProviderProcessPaths(
            cwd=directory,
            schema_path=directory / "output-schema.json",
            output_path=directory / "model-output.json",
            staged=False,
        )
        return

    plain_dir = _windows_plain_path(extended_dir)
    plain_schema = _windows_plain_path(extended_dir / "output-schema.json")
    plain_output = _windows_plain_path(extended_dir / "model-output.json")
    if (
        _windows_utf16_len(plain_dir) <= max_cwd_chars
        and max(
            _windows_utf16_len(plain_schema),
            _windows_utf16_len(plain_output),
        )
        <= max_file_chars
    ):
        yield _ProviderProcessPaths(
            cwd=Path(plain_dir),
            schema_path=Path(plain_schema),
            output_path=Path(plain_output),
            staged=False,
        )
        return

    temp_root_plain = _windows_plain_path(Path(tempfile.gettempdir()))
    probe_staged = Path(temp_root_plain) / "lxta-00000000"
    probe_cwd_units = _windows_utf16_len(str(probe_staged))
    if (
        probe_cwd_units > max_cwd_chars
        or max(
            _windows_utf16_len(str(probe_staged / "output-schema.json")),
            _windows_utf16_len(str(probe_staged / "model-output.json")),
        )
        > max_file_chars
    ):
        raise OSError(
            f"Provider staging directory exceeds Windows process path limit ({probe_cwd_units} UTF-16 code units); "
            "configure a shorter TEMP/TMP directory."
        )

    with tempfile.TemporaryDirectory(prefix="lxta-") as staged_root:
        staged_dir = Path(staged_root)
        plain_staged = _windows_plain_path(staged_dir)
        staged_schema = Path(plain_staged) / "output-schema.json"
        staged_output = Path(plain_staged) / "model-output.json"
        staged_cwd_units = _windows_utf16_len(plain_staged)
        if (
            staged_cwd_units > max_cwd_chars
            or max(
                _windows_utf16_len(str(staged_schema)),
                _windows_utf16_len(str(staged_output)),
            )
            > max_file_chars
        ):
            raise OSError(
                f"Provider staging directory exceeds Windows process path limit ({staged_cwd_units} UTF-16 code units); "
                "configure a shorter TEMP/TMP directory."
            )
        protect_private_path(staged_dir, directory=True)
        _write_bytes(
            staged_schema,
            read_regular_bytes(extended_dir / "output-schema.json", reject_hardlinks=False),
        )
        protect_private_path(staged_schema)
        try:
            yield _ProviderProcessPaths(
                cwd=Path(plain_staged),
                schema_path=staged_schema,
                output_path=staged_output,
                staged=True,
            )
        finally:
            staged_output_io = windows_extended_path(staged_output)
            try:
                staged_output_bytes = read_regular_bytes(staged_output_io, reject_hardlinks=False)
            except FileNotFoundError:
                staged_output_bytes = None
            if staged_output_bytes is not None:
                _write_bytes(
                    extended_dir / "model-output.json",
                    staged_output_bytes,
                )


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _result_proof(directory: Path, prepared: dict[str, Any]) -> dict[str, str]:
    extended = windows_extended_path(directory)
    return {
        "input_sha256": _digest(prepared["input"]),
        "assessment_sha256": hashlib.sha256(
            read_regular_bytes(extended / "assessment.json", reject_hardlinks=False)
        ).hexdigest(),
    }


def _write(path: Path, value: Any) -> None:
    encoded = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _write_bytes(path, encoded)


def prepare(
    input_path: Path, *, model: str, effort: str, service_tier: str,
    research_synthesis: bool = True,
    output_schema_revision: int | None = 2,
) -> dict[str, Any]:
    return effect_runtime_result(
        "benchmark.trajectory.prepare",
        {
            "input": read_regular_json(windows_extended_path(input_path), reject_hardlinks=False),
            "generation_defaults": output_schema_revision == 2,
            "config": {"model": model, "effort": effort, "service_tier": service_tier,
                       **({"output_schema_revision": output_schema_revision} if output_schema_revision is not None else {}),
                       **({"research_synthesis": True, "research_synthesis_revision": 2} if research_synthesis else {})},
        },
    )


def read_job(directory: Path) -> dict[str, Any]:
    receipt_path = windows_extended_path(directory) / "receipt.json"
    if sys.platform == "win32":
        if reject_symlink_or_non_regular_if_exists(receipt_path, reject_hardlinks=False) is None:
            raise FileNotFoundError(str(receipt_path))
        handle_ctx = open_binary_read_sharing_delete(receipt_path)
    else:
        handle_ctx = open_regular_binary_read(receipt_path, reject_hardlinks=False)
    with handle_ctx as stream:
        receipt = json.loads(stream.read().decode("utf-8"))
    if receipt.get("schema_version") != "trajectory_assessment_job_v1":
        raise ValueError("Unsupported trajectory assessment receipt")
    return receipt


def request_cancel(directory: Path) -> dict[str, Any]:
    extended = windows_extended_path(directory)
    receipt = read_job(extended)
    if receipt["status"] == "running":
        # The process owner handles its own child. Never signal a PID from a file.
        (extended / "cancel.request").touch(exist_ok=True)
    return {**receipt, "cancel_requested": receipt["status"] == "running"}


def _observed_usage(directory: Path) -> dict | None:
    """Provider observation survives output/qualification failure."""
    events = windows_extended_path(directory) / "events.jsonl"
    try:
        raw_events = read_regular_text(
            events, encoding="utf-8", errors="replace", reject_hardlinks=False
        )
    except FileNotFoundError:
        return None
    usage = None
    for line in raw_events.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
    return usage


def execute(
    prepared: dict[str, Any],
    output_root: Path,
    *,
    retry: bool = False,
    timeout_seconds: int = 900,
    codex: str = "codex",
    reuse_from: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Re-derive the request at the I/O boundary; do not trust caller-supplied
    # paths, prompts or schemas hidden in an otherwise valid prepared object.
    verified = effect_runtime_result(
        "benchmark.trajectory.prepare",
        {"input": prepared["input"], "config": prepared["config"]},
    )
    if prepared["analysis_key"] != verified["analysis_key"]:
        raise ValueError("Analysis input/config key mismatch")
    prepared = verified
    if reuse_from is not None:
        comparison = effect_runtime_result(
            "benchmark.trajectory.continuation", {**prepared, "previous": reuse_from}
        )
        if not comparison["can_reuse"]:
            raise ValueError("Changed evidence requires full reassessment")
    directory = windows_extended_path(
        windows_extended_path(output_root).resolve() / prepared["analysis_key"]
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = directory / "execution.lock"
    try:
        fd = open_exclusive_regular_write(lock, mode=0o600)
    except FileExistsError:
        return {
            "ok": False,
            "status": "busy",
            "directory": str(directory),
            "reason": "An execution owns this key; inspect its receipt before recovery.",
        }
    os.close(fd)
    process: subprocess.Popen[str] | None = None
    attempt_started = False
    prior_archive: Path | None = None
    started = time.monotonic()
    try:
        try:
            prior = read_job(directory)
        except FileNotFoundError:
            prior = None
        if prior is not None:
            if prior["status"] == "succeeded":
                # Revalidate both source applicability and model output before reuse.
                verified = effect_runtime_result(
                    "benchmark.trajectory.qualify",
                    {
                        **prepared,
                        "output": read_regular_json(
                            directory / "model-output.json",
                            reject_hardlinks=False,
                        ),
                    },
                )
                if not (retry and verified.get("display", {}).get("coverage", {}).get("missing", 0)):
                    _write(directory / "assessment.json", verified)
                    prior.update(_result_proof(directory, prepared))
                    _write(directory / "receipt.json", prior)
                    return {**prior, "reused": True}
            if not retry or prior["status"] == "running":
                return {
                    **prior,
                    "ok": False,
                    "reason": "Explicit retry is required for a terminal failed/cancelled attempt.",
                }
            # Keep failures and partially translated successful artifacts when
            # explicitly retrying the same complete analysis job.
            archive = directory / f"attempt-{prior['attempt']}"
            archive.mkdir(exist_ok=False)
            prior_archive = archive
            for name in (
                "receipt.json",
                "events.jsonl",
                "stderr.txt",
                "model-output.json",
                "assessment.json",
            ):
                path = directory / name
                if path.exists():
                    if name == "receipt.json":
                        # Status stays readable until the next running receipt
                        # commits; a process exit cannot look like a fresh job.
                        shutil.copyfile(path, archive / name)
                    else:
                        path.rename(archive / name)
            attempt = prior["attempt"] + 1
        else:
            attempt = 1
        (directory / "cancel.request").unlink(missing_ok=True)
        _write(directory / "input.json", prepared["input"])
        _write(directory / "output-schema.json", prepared["output_schema"])
        _write_bytes(directory / "prompt.txt", prepared["prompt"].encode("utf-8"))
        config = prepared["config"]
        # Keep native account routing while ignoring unrelated user tools and
        # rules. The shared host transport delegates credentials/refresh to
        # Codex; it supplies no endpoint, bearer token or account configuration.
        transport = shared_chatgpt_transport({}, {})
        # The desktop service pins its Chat account independently of an
        # unrelated terminal's CODEX_HOME. Use that existing host selection;
        # leave ordinary CLI environments and Codex-owned credentials intact.
        environment = dict(os.environ)
        if chat_home := environment.get("LOOPX_CHAT_CODEX_HOME"):
            environment["CODEX_HOME"] = chat_home
        provider = transport["model_provider"]
        transport_args = ["-c", f"model_provider={json.dumps(provider)}"]
        for key, value in transport["model_providers"][provider].items():
            transport_args.extend(["-c", f"model_providers.{provider}.{key}={json.dumps(value)}"])
        base_command = [
            codex,
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            *transport_args,
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--json",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "-c",
            'web_search="disabled"',
            "-m",
            config["model"],
            "-c",
            f"model_reasoning_effort={json.dumps(config['effort'])}",
            "-c",
            f"service_tier={json.dumps(config['service_tier'])}",
        ]
        receipt: dict[str, Any] = {
            "schema_version": "trajectory_assessment_job_v1",
            "ok": False,
            "status": "running",
            "analysis_key": prepared["analysis_key"],
            "method_version": prepared["method_version"],
            "scope": prepared["input"]["scope"],
            "config": config,
            "attempt": attempt,
            "directory": str(directory),
            "started_at_unix": time.time(),
            "analysis_wall_seconds": None,
            "usage": None,
            "served_service_tier": None,
            "reused": False,
        }
        _write(directory / "receipt.json", receipt)
        attempt_started = True
        if reuse_from is not None:
            # Same declared evidence, eligibility, scope and model contract.
            # Requalify against the new exact manifest; never splice labels or
            # add old metric totals to new ones. This path launches no child.
            output = {key: reuse_from["output"][key] for key in
                      ("assessments", "limitations", "episode_questions", "display_translations", "synthesis")
                      if key in reuse_from["output"]}
            result = effect_runtime_result(
                "benchmark.trajectory.qualify", {**prepared, "output": output}
            )
            _write(directory / "model-output.json", output)
            _write(directory / "assessment.json", result)
            receipt.update(
                status="succeeded", ok=True, reused=True,
                reused_from_analysis_key=reuse_from["analysis_key"],
                analysis_wall_seconds=time.monotonic() - started,
                **_result_proof(directory, prepared),
            )
            _write(directory / "receipt.json", receipt)
            return receipt
        with _provider_process_paths(directory) as process_paths:
            command = [
                *base_command,
                "--output-schema",
                str(process_paths.schema_path),
                "-o",
                str(process_paths.output_path),
                "-",
            ]
            with (
                open_regular_text_read(directory / "prompt.txt", encoding="utf-8", reject_hardlinks=False) as prompt,
                open_regular_text_write_truncate(directory / "events.jsonl", encoding="utf-8", mode=0o600) as events,
                open_regular_text_write_truncate(directory / "stderr.txt", encoding="utf-8", mode=0o600) as errors,
            ):
                try:
                    process = subprocess.Popen(
                        command,
                        cwd=process_paths.cwd,
                        stdin=prompt,
                        stdout=events,
                        stderr=errors,
                        env=environment,
                        text=True,
                        encoding="utf-8",
                    )
                    receipt["process_id"] = process.pid
                    _write(directory / "receipt.json", receipt)
                    while process.poll() is None:
                        cancelled = (directory / "cancel.request").exists()
                        if cancelled or time.monotonic() - started >= timeout_seconds:
                            _terminate_process(process)
                            receipt["status"] = "cancelled" if cancelled else "failed"
                            receipt["error"] = (
                                "cancelled by caller" if cancelled else "analysis timeout"
                            )
                            break
                        time.sleep(0.2)
                finally:
                    # Reap child before closing handles or removing a staged cwd
                    # (Windows refuses to remove a directory held by a live process).
                    if process is not None and process.poll() is None:
                        _terminate_process(process)
        if receipt["status"] == "running":
            if process.returncode:
                raise ValueError(
                    f"Codex exited {process.returncode}; inspect stderr.txt and events.jsonl"
                )
            output = read_regular_json(
                directory / "model-output.json", reject_hardlinks=False
            )
            result = effect_runtime_result(
                "benchmark.trajectory.qualify", {**prepared, "output": output}
            )
            _write(directory / "assessment.json", result)
            receipt.update(
                status="succeeded", ok=True, **_result_proof(directory, prepared)
            )
        receipt["usage"] = _observed_usage(directory)
        receipt["analysis_wall_seconds"] = time.monotonic() - started
        _write(directory / "receipt.json", receipt)
        return receipt
    except (Exception, KeyboardInterrupt) as exc:
        # One process-lifecycle boundary: persist failure without promoting partial output.
        if process is not None and process.poll() is None:
            _terminate_process(process)
        # Reuse validation and retry preparation still belong to the old
        # attempt. Their errors must not rewrite its status, cost or clock.
        if attempt_started:
            receipt = read_job(directory)
            receipt.update(
                ok=False,
                status="cancelled" if isinstance(exc, KeyboardInterrupt) else "failed",
                error=str(exc),
                analysis_wall_seconds=time.monotonic() - started,
                usage=_observed_usage(directory),
            )
            _write(directory / "receipt.json", receipt)
        elif prior_archive is not None:
            # Preparation did not create a new attempt. Restore its original
            # artifacts as well as its unchanged status, cost and clock.
            for path in prior_archive.iterdir():
                if path.name != "receipt.json":
                    path.replace(directory / path.name)
            (prior_archive / "receipt.json").unlink(missing_ok=True)
            prior_archive.rmdir()
        raise
    finally:
        lock.unlink(missing_ok=True)
