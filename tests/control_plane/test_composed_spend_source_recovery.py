import json
from pathlib import Path

import pytest
import test_quota_settlement_cli as cli
from test_quota_settlement_cli import _module_sqlite_runtime  # noqa: F401
from test_quota_authority_settlement_journey import _execute, _guard, _refresh, _source

from loopx.cli_commands import refresh_settlement


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_composed_settlement_recovers_after_canonical_spend_source_changes(
    tmp_path, monkeypatch, provider,
):
    project, runtime, registry, _, _ = _source(tmp_path, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    original = guard["heartbeat_receipt"]["settlement_identity"]

    # A separate CLI process makes a real canonical change between the two
    # spend projections. The app never uses this timing hook in production.
    hook_dir = tmp_path / "child-hook"
    hook_dir.mkdir()
    witness = hook_dir / "writer.json"
    writer = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "add", "--goal-id", cli.GOAL_ID, "--role", "agent", "--priority", "P2",
        "--text", "Validate another item concurrently.", "--operation-id", "concurrent-fixture", "--execute",
    ]
    (hook_dir / "sitecustomize.py").write_text(
        f"""import subprocess
import sys
from pathlib import Path
import loopx.quota as quota

original_decision = quota.build_quota_should_run
calls = 0

def interleave(*args, **kwargs):
    global calls
    calls += 1
    if calls == 2:
        result = subprocess.run([sys.executable, "-m", "loopx.entrypoint", *{writer!r}],
                                capture_output=True, text=True, check=True)
        Path({str(witness)!r}).write_text(result.stdout)
    return original_decision(*args, **kwargs)

if "spend-slot" in sys.argv:
    quota.build_quota_should_run = interleave
""",
        encoding="utf-8",
    )
    launch = refresh_settlement._run_owed_spend

    def launch_with_writer(argv, workspace: Path | None, timeout):
        with monkeypatch.context() as child:
            child.setenv("PYTHONPATH", str(hook_dir))
            return launch(argv, workspace, timeout)

    refresh_args = (
        "--vision-state", "vision_on_track", "--vision-summary", "Recover original quota settlement.",
        "--vision-acceptance", "Write back and debit once.", "--settle-turn", "--settlement-receipt",
    )
    with monkeypatch.context() as refresh:
        refresh.setattr(refresh_settlement, "_run_owed_spend", launch_with_writer)
        code, interrupted = _refresh(project, runtime, registry, *refresh_args)
    assert json.loads(witness.read_text())["added"] is True
    assert code == 1 and interrupted["appended"] is True, interrupted
    assert interrupted["settlement_identity"] == original
    assert interrupted["settlement_progress"]["state"] == "spend_required"
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 0

    owed = interrupted["settlement_owed"]
    assert owed["effect_id"] == original["effect_id"]
    code, rejected = _execute(owed["command"] + " --slots 2", project, runtime, registry)
    assert code == 1 and rejected["ok"] is False, rejected
    assert cli._spend_run_count(runtime) == 0

    # Retry through a fresh CLI process and read back the original refresh.
    with monkeypatch.context() as restarted:
        restarted.setenv("LOOPX_TEST_FORCE_SUBPROCESS_CLI", "1")
        code, recovered = _execute(owed["command"], project, runtime, registry)
        assert code == 0 and recovered["settlement_progress"]["state"] == "settled", recovered
        assert recovered["settlement_identity"] == original
        code, replay = _refresh(project, runtime, registry, *refresh_args)
    assert code == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert replay["settlement_identity"] == original
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 1
    assert interrupted["quota_spend"]["error_code"] == "quota_canonical_source_changed"
    assert interrupted["quota_spend"]["settlement_identity"] == original
