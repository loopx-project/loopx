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


def test_status_diagnostics_import_and_diagnose_branch_stay_isolated() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
from pathlib import Path
import loopx.cli_commands.status_diagnostics as status_diag

loaded_on_import = sorted(
    name for name in (
        "loopx.diagnose",
        "loopx.review_packet",
        "loopx.status",
        "loopx.handoff_budget",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.handoff.project_agent_context",
    )
    if name in sys.modules
)

status_diag.collect_diagnosis = lambda **_kwargs: {"ok": True, "selected": {}}
status_diag.render_diagnosis_markdown = lambda _payload: "ok"
args = argparse.Namespace(
    limit=5, goal_id=None, agent_id=None, available_capabilities=None, format="json"
)
rc = status_diag.handle_diagnose_command(
    args,
    registry_path=Path("registry.json"),
    runtime_root_arg=None,
    output_format=lambda _a: "json",
    print_payload=lambda _p, _f, _r: None,
)
loaded_after_diagnose = sorted(
    name for name in (
        "loopx.review_packet",
        "loopx.status",
        "loopx.handoff_budget",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.handoff.project_agent_context",
    )
    if name in sys.modules
)
print(json.dumps({
    "rc": rc,
    "loaded_on_import": loaded_on_import,
    "loaded_after_diagnose": loaded_after_diagnose,
}))
"""
    )
    assert probe["rc"] == 0
    assert probe["loaded_on_import"] == []
    assert probe["loaded_after_diagnose"] == []


def test_starter_registration_defers_heavy_imports_and_matches_defaults() -> None:
    probe = _run_probe(
        """
import argparse, json, sys
import loopx.cli_commands.starter as starter_cli

parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="command")
starter_cli.register_starter_commands(sub)
loaded = sorted(
    name for name in (
        "loopx.demo",
        "loopx.cli_commands.starter_bootstrap",
        "loopx.control_plane.handoff.cross_runtime_impl_review",
        "loopx.status",
    )
    if name in sys.modules
)
from loopx import demo
from loopx.control_plane.handoff import cross_runtime_impl_review as impl_review
defaults_match = (
    starter_cli.DEFAULT_REQUIREMENT == impl_review.DEFAULT_REQUIREMENT
    and starter_cli.DEFAULT_VERIFIER == impl_review.DEFAULT_VERIFIER
    and starter_cli.DEFAULT_IMPL_REVIEW_GOAL_ID == impl_review.DEFAULT_GOAL_ID
    and starter_cli.DEFAULT_IMPLEMENTER_AGENT_ID == impl_review.DEFAULT_IMPLEMENTER_AGENT_ID
    and starter_cli.DEFAULT_REVIEWER_AGENT_ID == impl_review.DEFAULT_REVIEWER_AGENT_ID
    and starter_cli.DEFAULT_DEMO_PROJECT == demo.DEFAULT_DEMO_PROJECT
    and starter_cli.DEFAULT_DEMO_GOAL_ID == demo.DEFAULT_DEMO_GOAL_ID
    and starter_cli.DEFAULT_DEMO_OBJECTIVE == demo.DEFAULT_DEMO_OBJECTIVE
    and starter_cli.DEFAULT_DEMO_USER_TODO == demo.DEFAULT_DEMO_USER_TODO
    and starter_cli.DEFAULT_DEMO_AGENT_TODO == demo.DEFAULT_DEMO_AGENT_TODO
)
print(json.dumps({"loaded": loaded, "defaults_match": defaults_match}))
"""
    )
    assert probe["loaded"] == []
    assert probe["defaults_match"] is True


def test_project_lifecycle_sinks_defers_heavy_imports() -> None:
    probe = _run_probe(
        """
import json, sys
from loopx.cli_commands.project_lifecycle_sinks import apply_external_sink_postcondition

payload = {"ok": True}
apply_external_sink_postcondition(
    payload,
    sink_result={"enabled": False},
    warning="warn",
    error="err",
)
loaded = sorted(
    name for name in (
        "loopx.extensions.lark.goal_channel_lifecycle",
        "loopx.extensions.runtime",
        "loopx.history",
        "loopx.paths",
    )
    if name in sys.modules
)
print(json.dumps({"ok": payload["ok"], "loaded": loaded}))
"""
    )
    assert probe["ok"] is True
    assert probe["loaded"] == []
