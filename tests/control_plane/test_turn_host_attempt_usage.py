"""Exercise Codex usage readback at the native Turn CLI boundary."""

import contextlib
import io
import json
import sys

import pytest

from canonical_authority_fixture import managed_module_sqlite_runtime
from loopx import release_manifest
from loopx.cli import main as cli_main
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from loopx.control_plane.turn_driver.journal_store import turn_journal_path
from tests.test_loopx_turn_codex_cli import _fake_codex
from tests.test_loopx_turn_driver import _write_live_fixture


@pytest.fixture(scope="module", autouse=True)
def _shared_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "turn-host-attempt-usage-sqlite"):
        yield


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_host_usage_preserves_attempt_and_validation_lineage(tmp_path, monkeypatch, provider):
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    binary, log = _fake_codex(tmp_path)
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    location = {"registry_path": registry, "runtime_root": runtime, "cwd": project}
    goal = "loopx-turn-fixture"
    scope = ("--goal-id", goal, "--agent-id", "codex-fixture")
    command = ("turn", "run-once", *scope, "--host", "codex-cli", "--codex-bin", str(binary),
               "--project", str(project), "--session-scope", "todo", "--codex-model", "fixture-model",
               "--context-strategy-mode", "off", "--no-global-sync", "--execute")

    def events(input_tokens, cached_input_tokens=300, output_tokens=80):
        monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([
            {"type": "turn.started"},
            {"type": "turn.completed", "usage": {"input_tokens": input_tokens,
                "cached_input_tokens": cached_input_tokens, "output_tokens": output_tokens,
                "private_material": "must-not-persist"}},
        ]))

    def run(instance, *, context, validator_exit=0):
        return run_json_cli_result(
            *command, "--todo-id", "todo_fixture0001", "--turn-instance-id", instance,
            "--iteration-context", context, "--validation-command-scope", "selected_todo",
            "--validation-command-json", json.dumps([sys.executable, "-c", f"raise SystemExit({validator_exit})"]),
            **location,
        )

    def inspect(key):
        code, receipt = run_json_cli_result(
            "turn", "inspect-journal", *scope, "--turn-key", key, **location,
        )
        assert code == 0 and receipt["journal_consistent"] is True and receipt["effects"] == [], receipt
        assert "codex_role_preview" not in receipt
        return receipt["host_attempt_usage"]

    events(1200)
    code, committed = run("usage-fresh", context="fresh")
    assert code == 0 and committed["status"] == "committed", committed
    key = committed["resume_turn_key"]
    sampled = inspect(key)
    assert sampled == {"recorded_attempts": 1, "unobserved_attempts": 0, "measurements": [
        {"attempt": 1, "usage": {"schema_version": "run_usage_v0", "measurement_kind": "absolute",
         "provider": "codex", "model": "fixture-model", "source_snapshot_id": f"{key}:host-attempt:1",
         "input_tokens": 1200, "cache_tokens": 300, "output_tokens": 80}},
    ]}
    journal = turn_journal_path(runtime, goal_id=goal, turn_key=key)
    saved = journal.read_bytes()
    assert b"must-not-persist" not in saved
    code, replay = run_json_cli_result(*command, "--resume-turn-key", key, **location)
    assert code == 0 and replay["replayed"] is True and not any(replay["effects"].values()), replay
    assert inspect(key) == sampled and journal.read_bytes() == saved
    assert len(log.read_text().splitlines()) == 1

    # Codex reports the accumulated thread total on resume.
    events(1800)
    code, resumed = run("usage-resumed", context="resume")
    assert code == 0 and resumed["status"] == "committed", resumed
    assert "resume" in json.loads(log.read_text().splitlines()[-1])
    unobserved = {"recorded_attempts": 1, "unobserved_attempts": 1, "measurements": []}
    assert inspect(resumed["resume_turn_key"]) == unobserved

    events(85, cached_input_tokens=12, output_tokens=10)
    code, failed = run("usage-failed-validation", context="fresh", validator_exit=7)
    assert code == 1 and failed["result_kind"] == "validation_failed", failed
    assert failed["effects"]["quota_spent"] is False
    [failed_attempt] = inspect(failed["resume_turn_key"])["measurements"]
    assert failed_attempt["usage"]["input_tokens"] == 85

    events(10, cached_input_tokens=11)
    code, malformed = run("usage-malformed-count", context="fresh")
    assert code == 0 and malformed["status"] == "committed", malformed
    assert inspect(malformed["resume_turn_key"]) == unobserved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_host_attempt_runtime_survives_retries_from_different_releases(tmp_path, monkeypatch, provider):
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    binary, log = _fake_codex(tmp_path)
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    goal = "loopx-turn-fixture"
    scope = ["--goal-id", goal, "--agent-id", "codex-fixture"]
    validator = [
        sys.executable, "-c",
        "from pathlib import Path; import sys; assert len(Path(sys.argv[1]).read_text().splitlines()) == 3",
        str(log),
    ]
    command = [
        "turn", "run-once", *scope, "--host", "codex-cli", "--codex-bin", str(binary),
        "--project", str(project), "--session-scope", "todo", "--codex-model", "fixture-model",
        "--context-strategy-mode", "off", "--validation-command-scope", "selected_todo",
        "--validation-command-json", json.dumps(validator), "--no-global-sync", "--execute",
    ]

    def cli(*arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli_main([*prefix, *arguments])
        return code, json.loads(output.getvalue())

    def select_release(release_id, revision):
        root = tmp_path / "releases" / release_id
        (root / "loopx").mkdir(parents=True)
        (root / "release.json").write_text(json.dumps({
            "schema_version": "loopx_release_manifest_v0",
            "release_id": release_id,
            "package": {"version": release_manifest.__version__},
            "source": {"kind": "github_archive", "git_commit": revision, "archive_sha256": "0" * 64},
        }), encoding="utf-8")
        monkeypatch.setattr(release_manifest, "__file__", str(root / "loopx" / "release_manifest.py"))
        return {"schema_version": "loopx_runtime_identity_v1", "release_id": release_id,
                "source_revision": revision, "package_version": release_manifest.__version__}

    def inspect(key):
        code, receipt = cli("turn", "inspect-journal", *scope, "--turn-key", key)
        assert code == 0 and receipt["journal_consistent"] is True and receipt["effects"] == [], receipt
        return receipt

    monkeypatch.setenv("FAKE_CODEX_FAIL", "1")
    code, initial = cli(
        *command, "--todo-id", "todo_fixture0001", "--turn-instance-id", "runtime-retry",
        "--iteration-context", "fresh",
    )
    assert code == 1 and initial["result_kind"] == "host_failure", initial
    key = initial["resume_turn_key"]
    assert "host_attempt_runtime" not in inspect(key)

    source_a = select_release("fixture-release-a", "a" * 40)
    retry = [*command, "--resume-turn-key", key, "--retry-failed-turn"]
    code, failed = cli(*retry)
    assert code == 1 and failed["result_kind"] == "host_failure", failed
    failed_journal = inspect(key)
    assert failed_journal["host_attempt_runtime"] == {
        "recorded_attempts": 2,
        "identities": [{"attempt": 2, "runtime_identity": source_a}],
        "unidentified_attempts": 1,
    }
    assert failed_journal["host_attempt_usage"]["unobserved_attempts"] == 2

    source_b = select_release("fixture-release-b", "b" * 40)
    monkeypatch.delenv("FAKE_CODEX_FAIL")
    monkeypatch.setenv("FAKE_CODEX_TURN_EVENTS", json.dumps([
        {"type": "turn.started"},
        {"type": "turn.completed", "usage": {
            "input_tokens": 120, "cached_input_tokens": 30, "output_tokens": 8,
        }},
    ]))
    code, committed = cli(*retry)
    assert code == 0 and committed["status"] == "committed", committed
    journal = turn_journal_path(runtime, goal_id=goal, turn_key=key)
    saved = journal.read_bytes()

    select_release("fixture-inspector", "c" * 40)
    inspected = inspect(key)
    assert inspected["host_attempt_runtime"] == {
        "recorded_attempts": 3,
        "identities": [{"attempt": 2, "runtime_identity": source_a},
                       {"attempt": 3, "runtime_identity": source_b}],
        "unidentified_attempts": 1,
    }
    [measurement] = inspected["host_attempt_usage"]["measurements"]
    assert measurement["attempt"] == 3 and measurement["usage"]["input_tokens"] == 120
    code, replay = cli(*command, "--resume-turn-key", key)
    assert code == 0 and replay["replayed"] is True and not any(replay["effects"].values()), replay
    assert journal.read_bytes() == saved
    assert len(log.read_text().splitlines()) == 3
