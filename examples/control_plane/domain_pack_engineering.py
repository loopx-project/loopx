"""Local engineering fixture for domain-pack-local-worktree-smoke.py.

Only a disposable synthetic worktree is writable. No user repository or
caller-supplied command is accepted. The local checks confer no BYOC authority.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from loopx.capabilities.anti_entropy.contract import AntiEntropyReceipt, RetirementBasis
from loopx.capabilities.anti_entropy.oracles import evaluate_diff_hygiene
from loopx.capabilities.change_quality.receipt import (
    build_change_quality_prepare_packet,
    record_change_quality_receipt,
    verify_change_quality_receipt,
)
from loopx.capabilities.issue_fix.acceptance_loop import (
    build_issue_fix_caller_repo_branch_packet,
)
from loopx.capabilities.public_safe_outbound import scan_texts

ENGINEERING_BUILTINS = (
    "issue-fix",
    "change-quality-qualification",
    "anti-entropy-governance",
    "public-safe-outbound",
)
BASE = """\
def legacy_count(n):
    return n // 4

def pages(n):
    return legacy_count(n)
"""
CANDIDATE = BASE.replace("n // 4", "(n + 3) // 4")
FIXED = "def pages(n):\n    return (n + 3) // 4\n"
VERIFIER = """\
from runpy import run_path
pages = run_path("pages.py")["pages"]
for n, expected in [(0, 0), (1, 1), (4, 1), (5, 2), (12, 3)]:
    if pages(n) != expected:
        raise SystemExit(1)
# version A
"""


def _git(repo: Path, *args: str) -> str:
    # Worktree creation also writes reflogs. Avoid identity discovery on offline hosts.
    identity = ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid"]
    return subprocess.run(
        ["git", *identity, *args],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout


def _issue_check(repo: Path) -> bool:
    packet = build_issue_fix_caller_repo_branch_packet(
        repo_path=str(repo),
        issue_branch="codex/page-count",
        execute=True,
        validation_command=shlex.join([sys.executable, "-I", "-S", "-B", "verify.py"]),
        validation_label="partial and exact page counts",
        timeout_seconds=10,
    )
    assert packet["ok"] and not packet["external_writes_performed"]
    review = packet["review_packet"]
    assert review["files_changed"] == ["pages.py", "verify.py"]
    assert review["ready"] == packet["caller_repo_branch"]["validation"]["passed"]
    return review["ready"]


def _exercise(root: Path) -> dict[str, Any]:
    seed, repo = root / "seed", root / "work"
    seed.mkdir()
    _git(seed, "init", "-b", "main")
    (seed / "pages.py").write_text(BASE)
    (seed / "verify.py").write_text(
        VERIFIER.replace("(1, 1), ", "").replace("(5, 2), ", "")
    )
    _git(seed, "add", "pages.py", "verify.py")
    _git(seed, "commit", "-s", "-m", "Synthetic pagination issue")
    _git(seed, "worktree", "add", "-b", "codex/page-count", str(repo), "main")
    source, verifier = repo / "pages.py", repo / "verify.py"
    runtime, registry = root / "runtime", root / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "engineering",
                        "repo": str(repo),
                        "control_plane": {
                            "change_quality_qualification": {
                                "enabled": True,
                                "strict_receipt": True,
                                "safe_fix": True,
                            }
                        },
                    }
                ],
            }
        )
    )
    args: dict[str, Any] = dict(
        registry_path=registry,
        runtime_root=runtime,
        goal_id="engineering",
        repo_path=repo,
        base_ref="main",
    )
    basis = RetirementBasis(target_symbols=("legacy_count",))

    def hygiene() -> AntiEntropyReceipt:
        return evaluate_diff_hygiene(_git(repo, "diff", "main"), basis, workspace=repo)

    # Functional evidence alone cannot prove the obsolete wrapper was retired.
    verifier.write_text(VERIFIER)
    source.write_text(BASE.replace("n // 4", "int(n / 4)"))
    assert not _issue_check(repo)
    source.write_text(CANDIDATE)
    assert _issue_check(repo) and hygiene().verdict == "rejected"
    before = build_change_quality_prepare_packet(**args)
    assert (
        before["status"] == "review_required" and before["policy"]["safe_fix"] is True
    )
    assert before["agent_contract"]["max_safe_fix_passes"] == 1
    assert before["scope"]["changed_files"] == ["pages.py", "verify.py"]
    source.write_text(FIXED)
    assert _issue_check(repo)
    retirement = hygiene()
    assert retirement.verdict == "passed" and retirement.retired_symbols == (
        "legacy_count",
    )
    prepared = build_change_quality_prepare_packet(**args)
    assert prepared["status"] == "review_required"
    assert (
        before["scope"]["scope_fingerprint"] != prepared["scope"]["scope_fingerprint"]
    )
    assert prepared["scope"]["changed_files"] == ["pages.py", "verify.py"]
    diff = _git(repo, "diff", "main")
    assert scan_texts({"patch": diff}).ok
    assert not scan_texts({"patch": diff + "\n+" + "/home" + "/fixture/input"}).ok

    # Record the fixture's exact final scope. The real receipt owner derives guardrails.
    result = prepared["agent_contract"]["result_template"]
    result["reuse"].update(
        summary="Keep pages as the single entry point.", evidence_refs=["path:pages.py"]
    )
    result["simplification"].update(
        outcome="fixed",
        summary="Inline the corrected count and remove legacy_count.",
        evidence_refs=["path:pages.py"],
        safe_fix_applied=True,
    )
    result["validation"][0].update(
        validator="page-count", scope="partial and exact pages"
    )
    result_path = root / "review.json"
    result_path.write_text(json.dumps(result))
    recorded = record_change_quality_receipt(
        **args, result_path=result_path, execute=True
    )
    assert recorded["ok"] and recorded["written"]
    receipt = Path(recorded["receipt_path"])
    original = receipt.read_bytes()

    def readback() -> None:
        check = verify_change_quality_receipt(**args)
        assert check["receipt_valid"] and check["receipt_id"] == recorded["receipt_id"]
        assert check["scope"]["scope_fingerprint"] == result["scope_fingerprint"]

    readback()
    readback()
    # Keep paths, length, timestamps and behavior fixed. Only bytes distinguish the stale review.
    stat = verifier.stat()
    verifier.write_text(VERIFIER.replace("version A", "version B"))
    os.utime(verifier, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert _issue_check(repo)
    stale = verify_change_quality_receipt(**args)
    assert stale["scope"]["changed_files"] == prepared["scope"]["changed_files"]
    assert stale["scope"]["scope_fingerprint"] != result["scope_fingerprint"]
    assert not stale["ok"] and stale["status"] == "stale_receipt"
    verifier.write_text(VERIFIER)
    readback()
    assert receipt.read_bytes() == original and source.read_text() == FIXED
    assert _git(repo, "diff", "main") == diff
    summary = {
        "builtins": ENGINEERING_BUILTINS,
        "workspace_provider": "local_git_worktree",
        "receipt_id": recorded["receipt_id"],
        "decision": recorded["decision"],
        "safe_fix_applied": recorded["receipt"]["result"]["simplification"][
            "safe_fix_applied"
        ],
        "retired": retirement.retired_symbols,
        "verifier_change": stale["status"],
    }
    assert scan_texts({"summary": json.dumps(summary)}).ok
    return summary


def run_engineering() -> dict[str, Any]:
    if not __debug__:
        raise RuntimeError("Engineering checks require Python assertions")
    with TemporaryDirectory(prefix="engineering-") as name:
        # Inherited GIT_DIR or GIT_INDEX_FILE could redirect the fixture's writes.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            HOME=name,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            LOOPX_USAGE_PING="0",
            LOOPX_RUNTIME_ROOT=str(Path(name) / "runtime"),
        )
        env.pop("LOOPX_REGISTRY", None)
        with patch.dict(os.environ, env, clear=True):
            return _exercise(Path(name).resolve())
