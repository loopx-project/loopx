from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_probe(code: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_pr_review_registration_defers_heavy_runtime_imports() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands.pr_review import register_pr_review_command
parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
register_pr_review_command(sub, lambda p: p.add_argument("--format", default="json"))
loaded = sorted(
    name for name in (
        "loopx.pr_review",
        "loopx.pr_review_merge_readiness",
        "loopx.capabilities.pr_review_queue",
        "loopx.capabilities.pr_review_queue.github_source",
        "loopx.capabilities.pr_review_queue.multirepo_scan",
        "loopx.codex_app_thread_activity",
        "loopx.control_plane.projects.registry_codec",
        "loopx.registry",
        "loopx.thread_agent_binding",
    )
    if name in sys.modules
)
print(json.dumps({"loaded": loaded}))
"""
    )
    assert probe["loaded"] == []


def test_dreaming_registration_defers_heavy_runtime_imports_and_matches_choices() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands.dreaming import (
    DREAMING_PROPOSAL_DECISION_CHOICES,
    register_dreaming_commands,
)
parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
register_dreaming_commands(sub, lambda p: p.add_argument("--format", default="json"))
loaded = sorted(
    name for name in (
        "loopx.dreaming",
        "loopx.history",
        "loopx.paths",
        "loopx.status",
    )
    if name in sys.modules
)
from loopx.dreaming import DREAMING_PROPOSAL_DECISIONS
print(json.dumps({
    "loaded": loaded,
    "choices_match": list(DREAMING_PROPOSAL_DECISION_CHOICES) == sorted(DREAMING_PROPOSAL_DECISIONS),
}))
"""
    )
    assert probe["loaded"] == []
    assert probe["choices_match"] is True


def test_ready_score_registration_defers_heavy_runtime_imports() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from loopx.cli_commands.ready_score import register_ready_score_command
parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
register_ready_score_command(sub, lambda p: p.add_argument("--format", default="json"))
loaded = sorted(
    name for name in (
        "loopx.doctor",
        "loopx.quota",
        "loopx.ready_score",
        "loopx.status",
        "loopx.control_plane.coordination.local_authority",
        "loopx.control_plane.quota.error_codes",
    )
    if name in sys.modules
)
print(json.dumps({"loaded": loaded}))
"""
    )
    assert probe["loaded"] == []


def test_pr_review_lazy_exports_preserve_monkeypatch_compatibility(monkeypatch) -> None:
    import loopx.cli_commands.pr_review as pr_review_cli

    monkeypatch.setattr(pr_review_cli, "normalize_pr_state_filter", lambda raw: f"patched:{raw}")
    assert pr_review_cli._resolve_pr_review_state_filter("open", target_exact_heads=[]) == "patched:open"
