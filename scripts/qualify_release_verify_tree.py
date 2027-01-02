"""Launch the explicitly selected offline VerifyTree checkout for a release candidate."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from typing import Any

from loopx.control_plane.testing.release_commit_qualification import (
    build_exact_release_commit_qualification,
    EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION,
    clean_release_revision,
    collect_release_source_identity,
    required_release_verify_tree_packs,
    reusable_verify_tree_pack,
)
from loopx.control_plane.testing.release_metadata import read_release_json, release_payload_digest
from loopx.file_lock import write_bytes_atomic


def _pack_environment(home: Path) -> dict[str, str]:
    env = {key: os.environ[key] for key in (
        "PATH", "LANG", "LC_ALL", "SYSTEMROOT", "PATHEXT", "TEMP", "TMP", "TMPDIR",
    ) if key in os.environ}
    cache = Path(os.environ.get("TIKTOKEN_CACHE_DIR") or Path.home() / ".cache" / "tiktoken").expanduser()
    if cache.is_dir():
        env["TIKTOKEN_CACHE_DIR"] = str(cache.resolve())
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONNOUSERSITE="1", PYTHONUTF8="1",
               LOOPX_USAGE_PING="0", UV_OFFLINE="1")
    return env


def _file_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def _launcher_entries(path: Path) -> list[tuple[int, int, int, int]]:
    # Resolving the final target loses intermediate links such as
    # bin/tool -> ../current/bin/tool where only "current" is replaced.
    entries = []
    pending = list(reversed(path.parts))
    current = Path()
    while pending:
        current /= pending.pop()
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            if len(entries) >= 64:
                raise OSError("too many links in release executable path")
            entries.append(_file_identity(info))
            pending.extend(reversed(current.readlink().parts))
            current = current.parent
        elif not pending:
            entries.append(_file_identity(info))
    return entries


def _file_digest(path: Path, *, executable: bool = False) -> str:
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if not executable:
            return digest
        return release_payload_digest((
            digest, _launcher_entries(path), _file_identity(os.fstat(stream.fileno())),
        ))


def release_tool_paths(tool_path: str, *, cwd: Path | None = None) -> tuple[str, ...]:
    # Keep the child environment unchanged. Empty PATH entries also mean
    # the child's working directory. Preserve symlinks and subsequent "..".
    entries = tool_path.split(os.pathsep)
    if cwd is not None:
        tool_path = os.pathsep.join(os.path.join(cwd, entry) for entry in entries)
    else:
        # A pack runs in a fresh temporary home. Only absolute entries
        # can be checked across invocations from the coordinator.
        tool_path = os.pathsep.join(entry for entry in entries if os.path.isabs(entry))
    paths = (shutil.which(name, path=tool_path) for name in ("node", "git", "uv"))
    return (sys.executable, *(path for path in paths if path))


def release_toolchain(tools: tuple[str, ...], files: list[Path]) -> str:
    """Fingerprint the actual interpreter, installed distributions and external release tools."""
    return release_payload_digest({
        "python": sys.version, "platform": sys.platform,
        "packages": sorted((d.name, d.version) for d in metadata.distributions()),
        "tools": [(t, _file_digest(Path(t), executable=True)) for t in tools],
        "files": [(str(f), _file_digest(f)) for f in files],
    })


def _inputs(core: Path, packs: Path, source: dict[str, Any], pin: str) -> str | None:
    """Fingerprint the private invocation locally. Never emit paths or dependency inventories."""
    # The pack can prefer the candidate's venv over the coordinator. Two venvs
    # may symlink the same binary while loading different distributions.
    venv = core / ".venv"
    python = venv / "bin" / "python"
    if python.exists() and (Path(sys.prefix).resolve() != venv.resolve() or Path(sys.executable) != python):
        return None
    env = _pack_environment(Path("."))
    files = [Path(__file__), Path(__file__).with_name("qualify_release_commit.py")]
    if cache := env.get("TIKTOKEN_CACHE_DIR"):
        files.extend(sorted(f for f in Path(cache).iterdir() if f.is_file()))
    return release_payload_digest({
        "source": source, "pin": pin, "core": str(core), "packs": str(packs), "env": env,
        "toolchain": release_toolchain(release_tool_paths(os.environ.get("PATH", os.defpath)), files),
    })


def _resume(path: Path, key: str, pack: str, commit: str, pin: str) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
            return None
        entry = read_release_json(path)
        if not isinstance(entry, dict) or set(entry) != {"inputs", "digest", "report", "binding"}:
            return None
        if entry["inputs"] != key or entry.pop("binding") != release_payload_digest(entry):
            return None
        report = entry.get("report")
        if isinstance(report, dict) and reusable_verify_tree_pack(
            report, pack=pack, commit=commit, pin=pin, digest=entry.get("digest"),
        ):
            return report
    except (ValueError, OSError, RecursionError):
        pass  # Missing or invalid local checkpoints require fresh execution.
    return None


def _pack_command(core: Path, runner: Path, pack_id: str, output: Path) -> list[str]:
    cmd = [
        sys.executable, str(runner), "--core-repo", str(core), "--pack", pack_id,
        "--release-evidence-out", str(output),
    ]
    if os.name == "posix" and signal.getsignal(signal.SIGINT) == signal.SIG_IGN:
        return [
            sys.executable,
            "-c",
            "import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); "
            "os.execv(sys.executable, [sys.executable, *sys.argv[1:]])",
            *cmd[1:],
        ]
    return cmd


def _run_pack(core: Path, runner: Path, pack_id: str, diagnostics: Path | None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="release-vt-") as tmp:
        home = Path(tmp).resolve()
        output = home / "evidence.json"
        print(f"Running offline VerifyTree pack {pack_id}", file=sys.stderr, flush=True)
        # Never route private runner output through a public console or receipt.
        with (tempfile.TemporaryFile() if diagnostics else nullcontext()) as capture:
            result = subprocess.run(
                _pack_command(core, runner, pack_id, output),
                cwd=home, env=_pack_environment(home),
                stdout=capture if capture is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT, check=False,
            )
            if result.returncode or not output.is_file() or output.is_symlink() or output.stat().st_size > 8192:
                if capture is not None and diagnostics is not None:
                    capture.seek(max(0, capture.seek(0, os.SEEK_END) - 65536))
                    try:
                        fd = os.open(diagnostics / f"{pack_id}.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as log:
                            log.write(capture.read(65536))
                    except OSError:
                        raise ValueError(f"offline VerifyTree pack {pack_id} failed, diagnostics unavailable") from None
                raise ValueError(f"offline VerifyTree pack {pack_id} failed or produced no full coverage evidence")
        try:
            report = read_release_json(output)
        except (OSError, ValueError) as exc:
            raise ValueError(f"invalid offline VerifyTree evidence for {pack_id}") from exc
        # Aggregate validation cannot detect two otherwise valid replies exchanged in transit.
        attestation = report.get("attestation") if isinstance(report, dict) else None
        if not isinstance(report, dict) or not isinstance(attestation, dict) or attestation.get("pack_id") != pack_id:
            raise ValueError(f"unexpected offline VerifyTree evidence for {pack_id}")
        return report


def run_release_verify_tree(
    *, core: Path, source: dict[str, Any], pack_repo: Path, expected_revision: str,
    output_dir: Path, resume: bool, diagnostics: Path | None = None, previous: object = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Collect full-pack evidence. No external checkout is discovered or executed during reduction."""
    packs = pack_repo.expanduser().resolve()
    runner_path = "scripts/run_verify_tree_pack.py"
    pinned = clean_release_revision(packs, tracked_path=runner_path)
    if pinned != expected_revision:
        raise ValueError("VerifyTree revision differs from the release pin")
    if core == packs or clean_release_revision(core) != source["git_commit"]:
        raise ValueError("VerifyTree requires the original candidate and a separate pack checkout")
    runner = packs / runner_path
    if not runner.is_file() or runner.resolve() != runner:
        raise ValueError("missing trusted VerifyTree runner")
    if diagnostics is not None:
        try:
            diagnostics.mkdir(mode=0o700)
        except OSError:
            raise ValueError("VerifyTree diagnostics require a new private directory") from None
    inputs = _inputs(core, packs, source, pinned) if resume else None
    # Relative lookups can differ for every pack. Keep checking the other
    # inputs during execution, but never reuse or publish a checkpoint.
    context = inputs if all(os.path.isabs(entry) for entry in os.get_exec_path()) else None
    pack_ids = required_release_verify_tree_packs()
    if context and isinstance(previous, dict) and previous.get("source") != source:
        # The same reducer verifies ancestry, schema, original commit and all
        # attestations. Never mix individual pack results from different commits.
        try:
            check = build_exact_release_commit_qualification({
                "schema_version": EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION,
                "candidate": source, "claims": {}, "qualifications": {"verify_tree": previous},
            }, observed_source=source, repo_root=core)
        except ValueError:
            check = {}
        if check.get("reused_qualification_ids") == ["verify_tree"]:
            origin = previous["source"]
            prior_key = _inputs(core, packs, origin, pinned)
            if prior_key and previous["summary"] == {"pinned_tree_sha": pinned, "packs": [
                _resume(output_dir / f"verify-tree-{pack}.checkpoint.json", prior_key,
                        pack, origin["git_commit"], pinned) for pack in pack_ids
            ]}:
                if (clean_release_revision(packs) != pinned or collect_release_source_identity(core) != source
                        or _inputs(core, packs, source, pinned) != context):
                    raise ValueError("VerifyTree inputs changed during release qualification")
                return previous["summary"], previous
    results = []
    for pack_id in pack_ids:
        checkpoint = output_dir / f"verify-tree-{pack_id}.checkpoint.json"
        report = _resume(checkpoint, context, pack_id, source["git_commit"], pinned) if context else None
        fresh = report is None
        if report is None:
            # A fresh attempt supersedes the old result even if the runner then fails.
            checkpoint.unlink(missing_ok=True)
            report = _run_pack(core, runner, pack_id, diagnostics)
        else:
            print(f"Resuming verified offline pack {pack_id}", file=sys.stderr, flush=True)
        if clean_release_revision(packs) != pinned or collect_release_source_identity(core) != source:
            raise ValueError("VerifyTree source changed during release qualification")
        if inputs and _inputs(core, packs, source, pinned) != inputs:
            raise ValueError("VerifyTree inputs changed during release qualification")
        if inputs and fresh:
            digest = release_payload_digest({"pinned_tree_sha": pinned, "packs": [report]})
            if not reusable_verify_tree_pack(
                report, pack=pack_id, commit=source["git_commit"], pin=pinned, digest=digest,
            ):
                raise ValueError("incomplete VerifyTree pack evidence")
            if context:
                entry = {"inputs": context, "digest": digest, "report": report}
                entry["binding"] = release_payload_digest(entry)
                write_bytes_atomic(checkpoint, json.dumps(entry).encode(), mode=0o600)
        results.append(report)
    return {"pinned_tree_sha": pinned, "packs": results}, None
