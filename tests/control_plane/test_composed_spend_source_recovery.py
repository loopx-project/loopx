import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import test_quota_settlement_cli as cli
from test_quota_settlement_cli import _module_sqlite_runtime  # noqa: F401
from test_quota_authority_settlement_journey import _execute, _guard, _refresh, _source

from loopx.cli_commands import refresh_settlement


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("timing", ["before", "after", "untyped"])
def test_refresh_reopens_only_an_unwritten_typed_source_conflict(tmp_path, monkeypatch, provider, timing):
    from loopx.cli_commands import project_lifecycle_refresh_state as command
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    project, runtime, registry, _, _ = _source(tmp_path, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"]
    original = guard["heartbeat_receipt"]["settlement_identity"]
    refresh = command.refresh_state_run
    attempts = []

    def conflict(**kwargs):
        attempts.append(kwargs["turn_instance_id"])
        if len(attempts) > 1:
            return refresh(**kwargs)
        if timing == "after":
            assert refresh(**kwargs)["appended"]
        error = ValueError if timing == "untyped" else StaleCanonicalQuotaSourceError
        raise error("quota canonical source changed; restart the complete guarded read")

    monkeypatch.setattr(command, "refresh_state_run", conflict)
    code, result = _refresh(project, runtime, registry, "--vision-state", "vision_on_track",
                            "--vision-summary", "Keep the admitted delivery.", "--vision-acceptance", "Record it once.")
    assert attempts == [cli.TURN_ID] * (2 if timing == "before" else 1)
    if timing == "before":
        assert code == 0 and result["appended"] and result["settlement_identity"] == original
    else:
        assert code == 1
    assert cli._classification_count(runtime, "validated_progress") == int(timing != "untyped")
    assert cli._classification_count(runtime, "quota_slot_spent") == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("conflict", [False, True])
def test_relative_refresh_uses_the_registry_root_through_settlement(tmp_path, monkeypatch, provider, conflict):
    from loopx.cli_commands import project_lifecycle_refresh_state as command
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    project, runtime, registry, _, _ = _source(tmp_path, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"]
    original = guard["heartbeat_receipt"]["settlement_identity"]
    outside = tmp_path / "outside" / "nested"
    outside.mkdir(parents=True)
    refresh = command.refresh_state_run
    attempts = []

    def refresh_once(**kwargs):
        attempts.append(kwargs["turn_instance_id"])
        if conflict and len(attempts) == 1:
            raise StaleCanonicalQuotaSourceError("Updated during refresh.")
        return refresh(**kwargs)

    monkeypatch.setattr(command, "refresh_state_run", refresh_once)
    args = ("--vision-state", "vision_on_track", "--vision-summary", "Retain the original task.",
            "--vision-acceptance", "Write back once.", "--delivery-workspace-path", str(project),
            "--settle-turn", "--settlement-receipt")
    code, result = _refresh(outside, Path("../runtime"), registry, *args)
    assert code == 0 and result["settlement_progress"]["state"] == "settled", result
    assert attempts == [cli.TURN_ID] * (2 if conflict else 1)
    assert result["settlement_identity"] == original
    code, replay = _refresh(project, runtime, registry, *args)
    assert code == 0 and replay["idempotent_replay"] and replay["settlement_identity"] == original
    assert cli._classification_count(runtime, "validated_progress") == cli._spend_run_count(runtime) == 1
    assert not (outside.parent / "runtime").exists()


def _write_preview_race_hook(tmp_path, runtime, registry):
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
    return hook_dir, witness


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_composed_settlement_recovers_after_canonical_spend_source_changes(
    tmp_path, monkeypatch, provider,
):
    project, runtime, registry, _, _ = _source(tmp_path, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    original = guard["heartbeat_receipt"]["settlement_identity"]

    hook_dir, witness = _write_preview_race_hook(tmp_path, runtime, registry)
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


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_spend_markdown_keeps_stale_preview_recovery(tmp_path, monkeypatch, provider):
    project, runtime, registry, _, _ = _source(tmp_path, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    original = guard["heartbeat_receipt"]["settlement_identity"]
    code, written = _refresh(project, runtime, registry)
    assert code == 0 and written["settlement_progress"]["state"] == "spend_required", written

    hook_dir, witness = _write_preview_race_hook(tmp_path, runtime, registry)
    argv = shlex.split(written["settlement_owed"]["command"])[1:]
    for json_only_option in ("--format", "--max-page-output-bytes"):
        index = argv.index(json_only_option)
        del argv[index:index + 2]
    with monkeypatch.context() as child:
        child.setenv("PYTHONPATH", str(hook_dir))
        result = subprocess.run(
            [sys.executable, "-m", "loopx.entrypoint", *argv], cwd=project,
            capture_output=True, encoding="utf-8", timeout=30, check=False,
        )
    markdown = result.stdout

    assert witness.exists(), markdown or result.stderr
    assert json.loads(witness.read_text())["added"] is True
    assert result.returncode == 1 and "- appended: `False`" in markdown, markdown
    assert "- error_code: `quota_canonical_source_changed`" in markdown
    assert f"- turn_instance_id: `{original['turn_instance_id']}`" in markdown
    assert "Rerun quota should-run with the original Turn identity." in markdown
    assert "Execute only its current settlement_owed command, if present." in markdown
    assert "quota_slot_spent" not in markdown
    assert cli._spend_run_count(runtime) == 0

    code, reentry = _guard(project, runtime, registry, turn_id=original["turn_instance_id"])
    assert code == 0 and reentry["settlement_progress"]["state"] == "spend_required", reentry
    owed = reentry["settlement_owed"]
    assert owed["effect_id"] == original["effect_id"]
    assert owed["command"] == written["settlement_owed"]["command"]
    code, settled = _execute(owed["command"], project, runtime, registry)
    assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_identity"] == original
    assert cli._spend_run_count(runtime) == 1
