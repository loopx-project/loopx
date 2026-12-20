"""Launch the explicitly selected offline VerifyTree checkout for a release candidate."""

from __future__ import annotations

from contextlib import nullcontext
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from loopx.control_plane.testing.release_commit_qualification import (
    clean_release_revision,
    collect_release_source_identity,
    required_release_verify_tree_packs,
)
from loopx.control_plane.testing.release_metadata import read_release_json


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


def run_release_verify_tree(
    *, core: Path, source: dict[str, Any], pack_repo: Path, expected_revision: str,
    diagnostics: Path | None = None,
) -> dict[str, Any]:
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
    results = []
    for pack_id in required_release_verify_tree_packs():
        with tempfile.TemporaryDirectory(prefix="release-vt-") as tmp:
            home = Path(tmp).resolve()
            output = home / "evidence.json"
            print(f"Running offline VerifyTree pack {pack_id}", file=sys.stderr, flush=True)
            # Never route private runner output through a public console or receipt.
            with (tempfile.TemporaryFile() if diagnostics else nullcontext()) as capture:
                result = subprocess.run(
                    [sys.executable, str(runner), "--core-repo", str(core), "--pack", pack_id,
                     "--release-evidence-out", str(output)],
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
            if not isinstance(attestation, dict) or attestation.get("pack_id") != pack_id:
                raise ValueError(f"unexpected offline VerifyTree evidence for {pack_id}")
            results.append(report)
        if clean_release_revision(packs) != pinned or collect_release_source_identity(core) != source:
            raise ValueError("VerifyTree source changed during release qualification")
    return {"pinned_tree_sha": pinned, "packs": results}
