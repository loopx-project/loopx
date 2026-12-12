"""End-to-end proof that a hard ceiling admits only the Host launcher's bound.

The managed CLI and a synthetic generic Host run in a real temporary File or
SQLite runtime. The Host records whether it was started, captures the request
it received, and echoes (or omits) the readback id LoopX gave it. No model or
paid provider is invoked.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.effect_runtime import effect_runtime_result
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_loopx_turn_driver import _write_live_fixture

GOAL_ID = "loopx-turn-fixture"
AGENT_ID = "codex-fixture"
TURN_ID = "spend-launch-fixture"
ENTRY_ID = "host-entry-fixture"

VALIDATION_SCRIPT = """
import json
import pathlib
import sys
json.load(sys.stdin)
artifact = pathlib.Path("fixture-artifact.txt")
raise SystemExit(0 if artifact.read_text(encoding="utf-8") == "validated" else 7)
"""


def _configure_rule(runtime: Path, *, mode: str) -> None:
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text("", encoding="utf-8")
    effect_runtime_result(
        "quota.spend_ceiling.manage",
        {
            "runtime_root": str(runtime),
            "goal_id": GOAL_ID,
            "operation": "configure",
            "execute": True,
            "unit": "tokens",
            "mode": mode,
            "window": "24h",
            "amount": 1000,
            "unknown_spend": "deny",
            "owner_reference": "fixture owner",
            "expected_revision": 0,
        },
        retry_safe=False,
    )


def _host_script(
    *, echo_readback: bool, require_bound: bool = True, wrong_readback: bool = False,
) -> str:
    # The bounded host argv limit (1,024 chars) rules out embedding fixture
    # paths, so the synthetic Host reads the capture path from the environment.
    return f"""
import json, os, pathlib, sys
r = json.load(sys.stdin)
p = pathlib.Path(os.environ["SPEND_TEST_CAPTURE"])
p.write_text(json.dumps(r))
b = r.get("spend_launch_bound")
if {require_bound!r}: assert isinstance(b, dict), "Host request carries no spend_launch_bound"
pathlib.Path("fixture-artifact.txt").write_text("validated")
o = {{"schema_version": "loopx_turn_result_v0", "turn_key": r["turn_key"],
 "result_kind": "validated_progress", "completed_phases": ["host_execute", "typed_result"],
 "classification": "fixture_progress", "recommended_action": "Continue the public fixture",
 "next_action": "Run the next public fixture check", "delivery_batch_scale": "implementation",
 "delivery_outcome": "outcome_progress",
 "vision_unchanged_reason": "The fixture objective remains unchanged."}}
if {echo_readback!r}: o["spend_launch_bound_readback"] = (
    "host-spend-bound:other-turn" if {wrong_readback!r} else b["readback_id"]
)
json.dump(o, sys.stdout)
"""


def _run_once(
    *,
    registry: Path,
    runtime: Path,
    project: Path,
    capture: Path,
    extra: list[str],
    echo_readback: bool = True,
    require_bound: bool = True,
    wrong_readback: bool = False,
) -> tuple[int, dict]:
    args = [
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "--format", "json",
        "turn", "run-once",
        "--host", "generic-cli",
        "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID,
        "--turn-instance-id", TURN_ID,
        "--project", str(project),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-command-json",
        json.dumps([sys.executable, "-c", _host_script(
            echo_readback=echo_readback, require_bound=require_bound,
            wrong_readback=wrong_readback,
        )]),
        "--validation-command-json", json.dumps([sys.executable, "-c", VALIDATION_SCRIPT]),
        "--spend-ceiling-guard",
        "--no-global-sync",
        "--execute",
        *extra,
    ]
    output = io.StringIO()
    previous = os.environ.get("SPEND_TEST_CAPTURE")
    os.environ["SPEND_TEST_CAPTURE"] = str(capture)
    try:
        with contextlib.redirect_stdout(output):
            code = cli_main(args)
    finally:
        if previous is None:
            os.environ.pop("SPEND_TEST_CAPTURE", None)
        else:
            os.environ["SPEND_TEST_CAPTURE"] = previous
    return code, json.loads(output.getvalue())


def _reservations(runtime: Path) -> list[dict]:
    readback = effect_runtime_result(
        "quota.spend_ceiling.manage",
        {"runtime_root": str(runtime), "goal_id": GOAL_ID, "operation": "read"},
        retry_safe=True,
    )
    return list(readback.get("outstanding_reserved") or [])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_an_operator_estimate_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture,
        extra=["--spend-estimate-amount", "100", "--spend-estimate-unit", "tokens"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    assert not capture.exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_admits_the_launcher_bound_and_requires_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    assert payload["effects"]["host_invoked"] is True
    request = json.loads(capture.read_text(encoding="utf-8"))
    bound = request["spend_launch_bound"]
    assert bound["unit"] == "tokens"
    assert bound["amount"] == 100
    assert bound["source"] == "host-adapter:generic-cli"
    assert bound["readback_id"].startswith("host-spend-bound:")
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["bounded"] is True
    assert reservations[0]["amount"] == 100


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_rejects_a_nonmatching_host_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, wrong_readback=True,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_without_host_readback_keeps_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, echo_readback=False,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    request = json.loads(capture.read_text(encoding="utf-8"))
    assert request["spend_launch_bound"]["amount"] == 100
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_soft_ceiling_keeps_the_operator_estimate_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="soft")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, require_bound=False, echo_readback=False,
        extra=["--spend-estimate-amount", "100", "--spend-estimate-unit", "tokens"],
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    assert payload["effects"]["host_invoked"] is True
    request = json.loads(capture.read_text(encoding="utf-8"))
    assert "spend_launch_bound" not in request
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["bounded"] is False
    assert reservations[0]["amount"] == 0
