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
from types import SimpleNamespace

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.cli_commands.host_bound_capability import argv_digest
from loopx.cli_commands.spend_ceiling_turn import (
    admit_turn_spend,
    host_launch_bound_from_args,
    settle_or_release_turn_spend,
)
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


def _configure_rule(
    runtime: Path, *, mode: str, amount: int = 1000, expected_revision: int = 0,
) -> dict:
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text("", encoding="utf-8")
    return effect_runtime_result(
        "quota.spend_ceiling.manage",
        {
            "runtime_root": str(runtime),
            "goal_id": GOAL_ID,
            "operation": "configure",
            "execute": True,
            "unit": "tokens",
            "mode": mode,
            "window": "24h",
            "amount": amount,
            "unknown_spend": "deny",
            "owner_reference": "fixture owner",
            "expected_revision": expected_revision,
        },
        retry_safe=False,
    )


def _host_script(
    *, echo_readback: bool, require_bound: bool = True, wrong_readback: bool = False,
    marker: str | None = None, record_usage: bool = False,
    failure: str | None = None, null_readback: bool = False,
) -> str:
    # The bounded host argv limit (1,024 chars) rules out embedding fixture
    # paths, so the synthetic Host reads the capture path from the environment.
    # A marker file names which program ran; the Host cwd is the Turn project.
    mark = (
        f'\npathlib.Path({marker!r}).write_text("ran")' if marker is not None else ""
    )
    usage = "" if not record_usage else (
        '\nindex = pathlib.Path(os.environ["SPEND_TEST_USAGE_INDEX"])\n'
        'row = {"schema_version": "run_usage_v0", "measurement_kind": "absolute",\n'
        ' "source_snapshot_id": "fixture-snapshot", "input_tokens": 7, "output_tokens": 5,\n'
        ' "provider": "fixture", "model": "fixture-model"}\n'
        'with index.open("a", encoding="utf-8") as f:\n'
        f'    print(json.dumps({{"goal_id": {GOAL_ID!r},\n'
        f'     "run_id": r.get("turn_instance_id") or {TURN_ID!r},\n'
        '     "generated_at": (__import__("datetime").datetime.now(__import__("datetime").UTC)\n'
        '      - __import__("datetime").timedelta(seconds=5)).isoformat(),\n'
        '     "usage": row}), file=f)\n'
    )
    return f"""
import json, os, pathlib, sys
r = json.load(sys.stdin){mark}
p = pathlib.Path(os.environ["SPEND_TEST_CAPTURE"])
p.write_text(json.dumps(r))
with pathlib.Path(str(p) + ".count").open("a") as c:
    c.write("1 ")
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
if {null_readback!r}: o["spend_launch_bound_readback"] = None
{usage}
# A bounded Host may record its usage and then fail before publishing a
# result; settlement must not treat that missing readback as proof.
if {failure!r} == "truncated_json":
    sys.stdout.write('{{"schema_version": "loopx_turn_result_v0"')
elif {failure!r} == "exit_7":
    sys.exit(7)
elif {failure!r} != "no_result":
    json.dump(o, sys.stdout)
"""



def _install_launcher(
    project: Path,
    *,
    echo_readback: bool,
    require_bound: bool = True,
    wrong_readback: bool = False,
    declare: bool = True,
    declared_digest_argv: list[str] | None = None,
    declared_max_tokens: int = 1000,
    directory: Path | None = None,
    marker: str | None = None,
    bare_name: bool = False,
    record_usage: bool = False,
    failure: str | None = None,
    null_readback: bool = False,
) -> list[str]:
    """Ship a real launcher file plus the capability it declares beside it.

    A hard bound is bound to the exact argparse argv, so a synthetic inline
    ``python -c`` Host can never carry one; the fixture writes an executable
    launcher and the JSON declaration its distribution would ship.
    """
    script = (directory or project) / "host-launcher"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        f"#!{sys.executable}\n" + _host_script(
            echo_readback=echo_readback, require_bound=require_bound,
            wrong_readback=wrong_readback, marker=marker,
            record_usage=record_usage, failure=failure,
            null_readback=null_readback,
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    argv = [script.name] if bare_name else [str(script)]
    if declare:
        declaration = script.with_name(script.name + ".loopx-host-bound.json")
        declaration.write_text(
            json.dumps({
                "schema_version": "loopx_host_bound_capability_v0",
                "launcher": str(script.resolve()),
                "argv_digest": argv_digest(declared_digest_argv or argv),
                "hard_bound": [
                    {"unit": "tokens", "max_amount": declared_max_tokens},
                ],
                "readback_field": "spend_launch_bound_readback",
            }),
            encoding="utf-8",
        )
    return argv


def _run_once(
    *,
    registry: Path,
    runtime: Path,
    project: Path,
    capture: Path,
    extra: list[str] | None = None,
    echo_readback: bool = True,
    require_bound: bool = True,
    wrong_readback: bool = False,
    host_argv: list[str] | None = None,
    turn_id: str = TURN_ID,
    guard: bool = True,
    record_usage: bool = False,
    failure: str | None = None,
    null_readback: bool = False,
) -> tuple[int, dict]:
    if host_argv is None:
        host_argv = _install_launcher(
            project, echo_readback=echo_readback,
            require_bound=require_bound, wrong_readback=wrong_readback,
            record_usage=record_usage, failure=failure,
            null_readback=null_readback,
        )
    args = [
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "--format", "json",
        "turn", "run-once",
        "--host", "generic-cli",
        "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID,
        "--turn-instance-id", turn_id,
        "--project", str(project),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-command-json",
        json.dumps(host_argv),
        "--validation-command-json", json.dumps([sys.executable, "-c", VALIDATION_SCRIPT]),
        *(["--spend-ceiling-guard"] if guard else []),
        "--no-global-sync",
        "--execute",
        *(extra or []),
    ]
    output = io.StringIO()
    previous = os.environ.get("SPEND_TEST_CAPTURE")
    previous_index = os.environ.get("SPEND_TEST_USAGE_INDEX")
    os.environ["SPEND_TEST_CAPTURE"] = str(capture)
    os.environ["SPEND_TEST_USAGE_INDEX"] = str(
        runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    )
    try:
        with contextlib.redirect_stdout(output):
            code = cli_main(args)
    finally:
        if previous is None:
            os.environ.pop("SPEND_TEST_CAPTURE", None)
        else:
            os.environ["SPEND_TEST_CAPTURE"] = previous
        if previous_index is None:
            os.environ.pop("SPEND_TEST_USAGE_INDEX", None)
        else:
            os.environ["SPEND_TEST_USAGE_INDEX"] = previous_index
    return code, json.loads(output.getvalue())


def _host_invocations(capture: Path) -> int:
    path = Path(str(capture) + ".count")
    if not path.exists():
        return 0
    return len(path.read_text(encoding="utf-8").split())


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
def test_standalone_host_budget_requires_the_spend_guard_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, guard=False,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_ceiling_guard_required"
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    assert _host_invocations(capture) == 0
    assert not capture.exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_a_host_without_a_capability_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    host_argv = _install_launcher(
        project, echo_readback=True, require_bound=False, declare=False,
    )

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_a_declaration_for_another_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    host_argv = _install_launcher(
        project, echo_readback=True,
        declared_digest_argv=["host-launcher", "--other-command"],
    )

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_a_request_above_the_declared_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    host_argv = _install_launcher(
        project, echo_readback=True, declared_max_tokens=50,
    )

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_an_inline_host_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    # The inline script only has to be a well-formed argv item: this case is
    # refused before the Host starts, because a command file is required before
    # LoopX can read the declaration that would make the bound executable.
    inline_argv = [sys.executable, "-c", "pass"]

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=inline_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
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
def test_hard_ceiling_replay_refuses_a_larger_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    host_argv = _install_launcher(project, echo_readback=True, require_bound=False)
    # The first attempt persisted a 100-token bound and then the process died
    # before the Host started, so the hold is reserved and no result exists.
    first_bound = host_launch_bound_from_args(
        SimpleNamespace(host="generic-cli", host_hard_token_budget=100), TURN_ID,
        host_argv=host_argv, project_root=project,
    )
    first = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=TURN_ID, launch_bound=first_bound,
    )
    assert first["admitted"] is True, first
    assert _reservations(runtime)[0]["amount"] == 100

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "200"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_replay_mismatch"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["amount"] == 100

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    request = json.loads(capture.read_text(encoding="utf-8"))
    assert request["spend_launch_bound"]["amount"] == 100
    reservations = _reservations(runtime)
    assert len(reservations) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_refuses_a_replay_of_a_released_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"
    host_argv = _install_launcher(project, echo_readback=True, require_bound=False)

    first_bound = host_launch_bound_from_args(
        SimpleNamespace(host="generic-cli", host_hard_token_budget=100), TURN_ID,
        host_argv=host_argv, project_root=project,
    )
    first = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=TURN_ID, launch_bound=first_bound,
    )
    assert first["admitted"] is True, first
    assert _reservations(runtime)[0]["amount"] == 100

    # A proved the Host never started and can no longer spend, so its hold is
    # gone. B then takes the whole window with its own Turn.
    released = settle_or_release_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=TURN_ID, host_started=False,
    )
    assert released is not None and released["released"] is True, released
    assert _reservations(runtime) == []

    other_id = "spend-launch-other-turn"
    other_bound = host_launch_bound_from_args(
        SimpleNamespace(host="generic-cli", host_hard_token_budget=100), other_id,
        host_argv=host_argv, project_root=project,
    )
    other = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=other_id, launch_bound=other_bound,
    )
    assert other["admitted"] is True, other
    held = _reservations(runtime)
    assert len(held) == 1
    assert held[0]["state"] == "reserved"
    assert held[0]["amount"] == 100

    # Retrying A repeats its historical request and binding, but the hold that
    # once covered it is terminal. The run must not launch at zero headroom.
    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=host_argv,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_reservation_terminal"
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["amount"] == 100


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unconfigured_guard_keeps_the_unguarded_result_wire(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """Without a bound, the Host result keeps the pre-guard field set."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, guard=False, echo_readback=False, require_bound=False,
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    assert "spend_launch_bound" not in json.loads(capture.read_text(encoding="utf-8"))
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unconfigured_guard_rejects_a_null_bound_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A null readback is still an unsupported field for an unbound launch."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, guard=False, echo_readback=False,
        require_bound=False, null_readback=True,
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    assert _host_invocations(capture) == 1
    assert _reservations(runtime) == []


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
    _configure_rule(runtime, mode="hard", amount=100)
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
    assert reservations[0]["launch_dispatch"] == "issued"
    assert _host_invocations(capture) == 1

    # A different Turn cannot start on the headroom this hold still occupies.
    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, echo_readback=False,
        turn_id="spend-launch-other-turn",
        extra=["--host-hard-token-budget", "100"],
    )
    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_ceiling_exceeded"
    assert _host_invocations(capture) == 1

    # Repeating the original request reads back its admission, but the one
    # launch permit was already handed to the attempt whose readback was lost.
    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, echo_readback=False,
        extra=["--host-hard-token-budget", "100"],
    )
    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_already_issued"
    assert _host_invocations(capture) == 1
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["launch_dispatch"] == "issued"


def _assert_hold_kept_for_unconfirmed_readback(payload: dict, runtime: Path) -> None:
    settlement = payload["spend_ceiling_settlement"]
    assert settlement["settled"] is False, settlement
    assert settlement["released"] is False, settlement
    assert settlement["reason"] == "spend_launch_bound_readback_unconfirmed"
    assert settlement["usage_visible"] is True, settlement
    assert settlement["actual"] == 12, settlement
    reservations = _reservations(runtime)
    assert len(reservations) == 1
    assert reservations[0]["state"] == "reserved"
    assert reservations[0]["launch_dispatch"] == "issued"
    assert reservations[0]["amount"] == 100


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_keeps_the_hold_when_usage_lands_without_the_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A visible usage row cannot settle a launch whose bound was unproven."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, echo_readback=False, record_usage=True,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    assert _host_invocations(capture) == 1
    _assert_hold_kept_for_unconfirmed_readback(payload, runtime)

    # The still-held bound keeps the remaining headroom covered: a second
    # Turn cannot launch on the tokens this unproven attempt may have spent.
    # The admission is called directly because the durable status now names
    # the published usage row as the latest run, which would fail the second
    # Turn's route planning for an unrelated reason.
    bound = host_launch_bound_from_args(
        SimpleNamespace(
            host="generic-cli",
            host_hard_token_budget=88,
            spend_host_token_budget=None,
            spend_host_cost_budget=None,
        ),
        "spend-launch-other-turn",
        host_argv=_install_launcher(
            project, echo_readback=False, record_usage=True,
        ),
        project_root=project,
    )
    admitted = admit_turn_spend(
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        turn_instance_id="spend-launch-other-turn",
        launch_bound=bound,
    )
    assert admitted["admitted"] is False, admitted
    assert admitted["decision"]["reason_code"] == "spend_ceiling_exceeded"
    assert _host_invocations(capture) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("failure", ["no_result", "truncated_json", "exit_7"])
def test_hard_ceiling_keeps_the_hold_when_a_failed_host_still_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, failure: str,
) -> None:
    """A host that records usage and then fails never proved its bound applied.

    No result, a truncated result and a non-zero exit all reach the host
    failure stage before any readback fact exists, so settlement must keep the
    reservation instead of grading the visible usage as a completed launch.
    """
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, record_usage=True, failure=failure,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    assert _host_invocations(capture) == 1
    _assert_hold_kept_for_unconfirmed_readback(payload, runtime)
    assert "turn_run_once_complete" not in json.dumps(payload, ensure_ascii=False)

    # The retained hold keeps the unmeasured remainder covered: a second Turn
    # asking for the other 88 tokens is denied while the first may have spent.
    bound = host_launch_bound_from_args(
        SimpleNamespace(
            host="generic-cli",
            host_hard_token_budget=88,
            spend_host_token_budget=None,
            spend_host_cost_budget=None,
        ),
        "spend-launch-other-turn",
        host_argv=_install_launcher(
            project, echo_readback=True, record_usage=True,
        ),
        project_root=project,
    )
    admitted = admit_turn_spend(
        runtime_root=runtime,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        turn_instance_id="spend-launch-other-turn",
        launch_bound=bound,
    )
    assert admitted["admitted"] is False, admitted
    assert admitted["decision"]["reason_code"] == "spend_ceiling_exceeded"
    assert _host_invocations(capture) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_keeps_the_hold_when_a_wrong_readback_lands_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A mismatched echo is rejected even when the usage row is complete."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, wrong_readback=True, record_usage=True,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] != "committed"
    _assert_hold_kept_for_unconfirmed_readback(payload, runtime)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_settles_when_usage_and_readback_are_both_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """The same usage row settles once the bound readback validates."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, record_usage=True,
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    settlement = payload["spend_ceiling_settlement"]
    assert settlement["settled"] is True, settlement
    assert settlement["usage_visible"] is True
    assert settlement["reservation"]["state"] == "settled"
    assert settlement["reservation"]["actual"] == 12
    reservations = _reservations(runtime)
    assert [r["state"] for r in reservations] == ["settled"]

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

@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_resolves_the_launcher_the_host_will_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A bare name means the Host's working directory, not the CLI's."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    caller = tmp_path / "caller-cwd"
    # Two same-named programs. Only the caller's declares the bound, so the
    # old resolution order certified one launcher and the Host ran the other.
    _install_launcher(
        caller, echo_readback=True, directory=caller, marker="ran-caller.txt",
        bare_name=True,
    )
    assert _install_launcher(
        project, echo_readback=True, require_bound=False, declare=False,
        marker="ran-project.txt", bare_name=True,
    ) == ["host-launcher"]
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", os.pathsep.join([".", os.environ["PATH"]]))
    # The Host cwd is the project, so a "." PATH entry names the project.
    assert (project / "host-launcher").is_file()

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=["host-launcher"],
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_unavailable"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_bound_unavailable"
    assert _host_invocations(capture) == 0
    assert not capture.exists()
    assert not (project / "ran-project.txt").exists()
    assert _reservations(runtime) == []


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hard_ceiling_runs_the_launcher_found_on_the_project_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """An absolute PATH entry selects the same declared launcher in both."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard")
    capture = project / "host-request.json"
    tools = tmp_path / "tools"
    _install_launcher(
        tools, echo_readback=True, directory=tools, marker="ran-tools.txt",
        bare_name=True,
    )
    # A same-named, undeclared program in the project must not shadow PATH.
    _install_launcher(
        project, echo_readback=True, require_bound=False, declare=False,
        marker="ran-project.txt", bare_name=True,
    )
    monkeypatch.setenv("PATH", os.pathsep.join([str(tools), os.environ["PATH"]]))

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, host_argv=["host-launcher"],
        extra=["--host-hard-token-budget", "100"],
    )

    assert code == 0, payload
    assert payload["status"] == "committed"
    assert _host_invocations(capture) == 1
    assert (project / "ran-tools.txt").is_file()
    assert not (project / "ran-project.txt").exists()
    assert len(_reservations(runtime)) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_pending_soft_admission_cannot_launch_after_policy_turns_hard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A hold admitted under a soft rule cannot launch after rules turn hard."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    first = _configure_rule(runtime, mode="soft", amount=1000)
    admission = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=TURN_ID,
    )
    assert admission["admitted"] is True, admission
    reservation = admission["reservation"]
    assert reservation["launch_dispatch"] == "pending"
    assert reservation["state"] == "reserved"
    assert reservation["bounded"] is False
    assert reservation["amount"] == 0

    # Simulate an interruption after admission and before Host launch, during
    # which the owner tightens the ceiling from soft to hard.
    changed = _configure_rule(
        runtime, mode="hard", amount=1000,
        expected_revision=int(first["configuration_revision"]),
    )
    assert changed["configuration_revision"] == first["configuration_revision"] + 1

    capture = project / "host-request.json"
    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, require_bound=False, echo_readback=False,
    )

    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_policy_changed"
    assert _host_invocations(capture) == 0
    assert not capture.exists()
    assert not (project / "fixture-artifact.txt").exists()
    held = _reservations(runtime)
    assert len(held) == 1
    assert held[0]["state"] == "reserved"
    assert held[0]["bounded"] is False
    assert held[0]["amount"] == 0
    assert held[0]["launch_dispatch"] == "pending"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unchanged_soft_admission_issues_one_launch_across_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """An unchanged policy still launches once and refuses a second process."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="soft", amount=1000)
    admission = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=TURN_ID,
    )
    assert admission["admitted"] is True, admission
    assert admission["reservation"]["launch_dispatch"] == "pending"
    capture = project / "host-request.json"

    # The Host starts but returns no result, so the Turn stays retryable while
    # the one launch permit is already consumed.
    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, require_bound=False, echo_readback=False,
        failure="no_result",
    )
    assert code == 1, payload
    assert payload["status"] != "committed"
    assert _host_invocations(capture) == 1
    held = _reservations(runtime)
    assert len(held) == 1
    assert held[0]["state"] == "reserved"
    assert held[0]["launch_dispatch"] == "issued"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project,
        capture=capture, require_bound=False, echo_readback=False,
        failure="no_result",
    )
    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied"
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_already_issued"
    assert _host_invocations(capture) == 1
    held = _reservations(runtime)
    assert len(held) == 1
    assert held[0]["state"] == "reserved"
    assert held[0]["launch_dispatch"] == "issued"


def _merge_host_usage_into_writeback(runtime: Path, turn_id: str) -> None:
    """Match the production index shape for a completed Turn.

    A production writeback record carries the host's usage block, so one run
    keeps one index row (``history.append_run_index_record`` merges it). The
    synthetic Host publishes its usage as a separate row, which the coverage
    reader cannot attribute to the writeback row. Merge the same block into the
    writeback row so the next admission is graded on a complete measurement.
    """
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    rows = [
        json.loads(line)
        for line in index.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    usage = next(
        row["usage"] for row in rows
        if row.get("run_id") == turn_id and row.get("usage") is not None
    )
    for row in rows:
        if row.get("turn_instance_id") == turn_id and row.get("usage") is None:
            row["usage"] = usage
            break
    index.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
    )


def _spend_read(runtime: Path) -> dict:
    return effect_runtime_result(
        "quota.spend_ceiling.manage",
        {"runtime_root": str(runtime), "goal_id": GOAL_ID, "operation": "read"},
        retry_safe=True,
    )


def _requalify_launcher(runtime: Path, profile_id: str) -> dict:
    return effect_runtime_result(
        "quota.spend_ceiling.manage",
        {
            "runtime_root": str(runtime),
            "goal_id": GOAL_ID,
            "operation": "requalify_launcher",
            "launcher_profile": {"id": profile_id, "unit": "tokens"},
            "owner_reference": "fixture owner revalidation",
            "requalification_evidence": (
                "fixture host smoke applied and echoed its declared bound"
            ),
        },
        retry_safe=False,
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_a_measured_breach_disqualifies_the_launcher_until_requalified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A 10-token launch that spends 12 loses its next hard permit.

    The second Turn uses a new id, the same launcher file and the same
    declaration as the first. Its history rows are complete and the ceiling
    still has 88 tokens of headroom, so only the launcher disqualification can
    stop it. The Host must not start until the owner records evidence.
    """
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        record_usage=True, extra=["--host-hard-token-budget", "10"],
    )
    assert code == 0, payload
    settlement = payload["spend_ceiling_settlement"]
    assert settlement["reason_code"] == "spend_reservation_breach", settlement
    assert settlement["reservation"]["actual"] == 12
    assert _host_invocations(capture) == 1
    _merge_host_usage_into_writeback(runtime, TURN_ID)
    readback = _spend_read(runtime)
    unqualified = readback["unqualified_launchers"]
    assert len(unqualified) == 1, readback
    profile_id = unqualified[0]["profile_id"]
    assert unqualified[0]["breach"]["actual"] == 12

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        record_usage=True, turn_id="spend-launch-fixture-2",
        extra=["--host-hard-token-budget", "10"],
    )
    assert code == 1, payload
    assert payload["status"] == "spend_ceiling_denied", payload
    assert payload["spend_ceiling"]["reason_code"] == "spend_launch_launcher_unqualified"
    assert payload["effects"] == {
        "host_invoked": False,
        "state_written": False,
        "quota_spent": False,
        "scheduler_acknowledged": False,
    }
    assert _host_invocations(capture) == 1
    assert [
        r["request_id"] for r in _reservations(runtime)
    ] == [f"turn-spend:{TURN_ID}"]

    requalified = _requalify_launcher(runtime, profile_id)
    assert requalified["requalified"]["requalification"] is not None
    assert _spend_read(runtime)["unqualified_launchers"] == []

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        record_usage=True, turn_id="spend-launch-fixture-3",
        extra=["--host-hard-token-budget", "10"],
    )
    assert code == 0, payload
    assert payload["status"] == "committed", payload
    assert _host_invocations(capture) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_a_launcher_settling_inside_its_bound_needs_no_requalification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """The 12-token per-launch declaration is a control, not a breach."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        record_usage=True, extra=["--host-hard-token-budget", "12"],
    )
    assert code == 0, payload
    settlement = payload["spend_ceiling_settlement"]
    assert settlement["reservation"]["state"] == "settled", settlement
    assert "reason_code" not in settlement or settlement["reason_code"] is None
    assert _spend_read(runtime)["unqualified_launchers"] == []
    assert _host_invocations(capture) == 1
    _merge_host_usage_into_writeback(runtime, TURN_ID)

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        record_usage=True, turn_id="spend-launch-fixture-2",
        extra=["--host-hard-token-budget", "12"],
    )
    assert code == 0, payload
    assert payload["status"] == "committed", payload
    assert _host_invocations(capture) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_a_pending_permit_is_refused_after_its_launcher_breaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """A permit admitted before the breach cannot dispatch after it."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    _configure_rule(runtime, mode="hard", amount=100)
    capture = project / "host-request.json"
    host_argv = _install_launcher(project, echo_readback=True, record_usage=True)

    pending_turn = "spend-launch-pending"
    bound = host_launch_bound_from_args(
        SimpleNamespace(
            host="generic-cli",
            host_hard_token_budget=10,
            spend_host_token_budget=None,
            spend_host_cost_budget=None,
        ),
        pending_turn,
        host_argv=host_argv,
        project_root=project,
    )
    admitted = admit_turn_spend(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=pending_turn, launch_bound=bound,
    )
    assert admitted["admitted"] is True, admitted

    code, payload = _run_once(
        registry=registry, runtime=runtime, project=project, capture=capture,
        host_argv=host_argv, record_usage=True,
        extra=["--host-hard-token-budget", "10"],
    )
    assert code == 0, payload
    assert payload["spend_ceiling_settlement"]["reason_code"] == "spend_reservation_breach"

    from loopx.cli_commands.spend_ceiling_turn import begin_turn_spend_launch

    refused = begin_turn_spend_launch(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=pending_turn,
    )
    assert refused["allowed"] is False, refused
    assert refused["reason_code"] == "spend_launch_launcher_unqualified"
    residency = next(
        r for r in _reservations(runtime)
        if r["request_id"] == f"turn-spend:{pending_turn}"
    )
    assert residency["launch_dispatch"] == "pending"
    assert _host_invocations(capture) == 1

    _requalify_launcher(runtime, residency["launch_profile"]["id"])
    issued = begin_turn_spend_launch(
        runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID,
        turn_instance_id=pending_turn,
    )
    assert issued["allowed"] is True, issued
