"""An unclaimed binding Todo whose original agent holds the active lease can
still complete its execution-loss closeout through the packet's claim step.

Issue #10842: a managed wrapper re-acquired the task lease for the same agent
at a higher generation while the binding Todo never recorded ``claimed_by``.
The closeout verdict requires the recorded claim, and the recovery packet
offered no step that sets it, so every later Turn for that agent stayed
refused. The packet must project the thin ``todo claim`` step exactly when
the active lease already belongs to the original agent; a competing owner or
a recorded claim must not receive it.
"""
from __future__ import annotations

import json
import shlex
from datetime import datetime, timedelta
from collections.abc import Callable

import pytest
from loopx.entrypoint import main as cli_main

from canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    managed_module_sqlite_runtime,
)
from codex_checkpoint_fixture import read_cli_policy_payload
from loopx.control_plane.coordination import local_authority
from tests.control_plane.test_quota_settlement_cli import _write_fixture


GOAL = "settlement-cli-fixture"
OWNER = "codex-settlement-cli"
PEER = "replacement-settlement-worker"
TODO = "todo_fixture_settlement"
TURN = "original-prepared-turn"


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite Effect runtime across this module."""
    with managed_module_sqlite_runtime(
        tmp_path_factory, "unclaimed-todo-closeout-sqlite-runtime",
    ) as runtime_tmp:
        yield runtime_tmp


def _fixture(tmp_path, monkeypatch, capsys, provider, *, claimed: bool) -> Callable[..., tuple[int, dict]]:
    project, runtime, registry = _write_fixture(tmp_path, claimed=claimed)
    configuration = json.loads(registry.read_text())
    goal = configuration["goals"][0]
    goal["coordination"]["registered_agents"] = [OWNER, PEER]
    registry.write_text(json.dumps(configuration))
    state = project / goal["state_file"]
    initialize_canonical_source_fixture(
        runtime, GOAL, state_path=state, provider=provider, handoff_mode="hard_lease",
    )

    def cli(*argv: str) -> tuple[int, dict]:
        # This callable always exercises the real public parser and dispatcher.
        with monkeypatch.context() as context:
            context.chdir(project)
            code = cli_main([
                "--registry", str(registry), "--runtime-root", str(runtime),
                "--format", "json", *argv,
            ])
        return code, read_cli_policy_payload(capsys.readouterr().out, returncode=code)

    return cli


def _lease(cli) -> dict:
    code, inspected = cli("task-lease", "inspect", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0, inspected
    assert isinstance(inspected["lease"], dict)
    return inspected["lease"]


def _acquire(cli, owner: str, key: str) -> dict:
    """The managed wrapper path: acquire the task lease without a Todo claim."""
    code, acquired = cli("task-lease", "acquire", "--goal-id", GOAL, "--todo-id", TODO,
                         "--owner", owner, "--idempotency-key", key, "--ttl-seconds", "600")
    assert code == 0, acquired
    return _lease(cli)


def _release(cli, lease: dict) -> None:
    code, released = cli("task-lease", "release", "--goal-id", GOAL, "--todo-id", TODO,
                         "--owner", lease["owner"], "--idempotency-key", lease["idempotency_key"],
                         "--expected-version", str(lease["version"]))
    assert code == 0, released


def _guard(turn: str, *, todo: bool = True) -> list[str]:
    return ["quota", "should-run", "--codex-app", "--context-delivery", "off",
            "--goal-id", GOAL, "--agent-id", OWNER,
            *(["--todo-id", TODO] if todo else []),
            "--turn-instance-id", turn]


def _prepare_lost_generation(cli, *, reacquire_owner: str, reacquire_key: str) -> dict:
    """Admit the original Turn, end its lease, then re-acquire for one agent.

    The wrapper re-acquisition fences the prepared generation (higher epoch and
    version under a new key) and leaves one ACTIVE lease, matching the report.
    """
    original = _acquire(cli, OWNER, "wrapper-epoch-1")
    code, admitted = cli(*_guard(TURN))
    assert code == 0 and admitted["normal_delivery_allowed"] is True, admitted
    assert admitted["heartbeat_receipt"]["closeout_required"] is True
    assert admitted["execution_preparation"]["lease_epoch"] == original["lease_epoch"]
    _release(cli, original)
    reacquired = _acquire(cli, reacquire_owner, reacquire_key)
    assert reacquired["lease_epoch"] > original["lease_epoch"]
    assert reacquired["version"] > original["version"]
    assert reacquired["idempotency_key"] != original["idempotency_key"]
    assert reacquired["owner"] == reacquire_owner
    assert reacquired["status"] == "active"
    return reacquired


def _recovery_probe(cli) -> tuple[dict, list[str]]:
    code, blocked = cli(*_guard("successor-probe-turn", todo=False))
    assert code == 0, blocked
    debt = blocked["unsettled_host_turn_recovery"]
    assert isinstance(debt, dict), blocked
    actions = blocked["interaction_contract"]["cli_channel"]["next_cli_actions"]
    return debt, actions


def _bound_claim_tokens(actions, *, owner: str, lease: dict) -> list[str]:
    """The packet's one claim step, bound to the observed lease generation."""
    claims = [command for command in actions if " todo claim " in f" {command} "]
    assert len(claims) == 1, actions
    tokens = shlex.split(claims[0])
    assert tokens[tokens.index("--claimed-by") + 1] == owner
    assert "--thin" in tokens
    key = tokens[tokens.index("--require-lease-idempotency-key") + 1]
    version = tokens[tokens.index("--require-lease-expected-version") + 1]
    assert key == lease["idempotency_key"]
    assert version == str(lease["version"])
    return tokens


def _run_claim(cli, tokens: list[str]) -> tuple[int, dict]:
    return cli(*tokens[tokens.index("todo"):])


def _assert_lease_unchanged(cli, lease: dict) -> dict:
    current = _lease(cli)
    assert (current["idempotency_key"], current["version"], current["lease_epoch"],
            current["status"]) == (lease["idempotency_key"], lease["version"],
                                   lease["lease_epoch"], lease["status"])
    return current


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_packet_projects_claim_step_then_the_closeout_completes(tmp_path, monkeypatch, capsys, provider):
    """claim -> closeout -> guard clean -> sibling admitted, on one temp registry."""
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=False)
    reacquired = _prepare_lost_generation(
        cli, reacquire_owner=OWNER, reacquire_key="wrapper-epoch-2",
    )

    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    proof = debt["execution_loss"]
    assert proof["current_owner"] == OWNER
    assert proof["current_lease_idempotency_key"] == reacquired["idempotency_key"]
    assert proof["unclaimed_original_active_lease"] is True
    claim_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=reacquired)

    # Executing the projected claim records the missing holder and must leave
    # the active lease generation untouched for the closeout proof.
    code, claimed = _run_claim(cli, claim_tokens)
    assert code == 0, claimed
    after_claim = _assert_lease_unchanged(cli, reacquired)
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and listed["todo"]["claimed_by"] == OWNER, listed

    # The projected closeout preview now qualifies and the real closeout settles
    # the original Turn without spend, using the unchanged lease key/version.
    [preview_command] = [
        action for action in actions
        if "--execution-loss-closeout" in action and "--dry-run" in action
    ]
    preview_tokens = shlex.split(preview_command)
    assert preview_tokens[-1] == "--dry-run"
    args = preview_tokens[1:]
    args[args.index("<current-key>")] = after_claim["idempotency_key"]
    args[args.index("<current-version>")] = str(after_claim["version"])
    code, preview = cli(*args)
    assert code == 0 and preview["would_close_without_spend"] is True, preview
    assert preview["appended"] is False
    code, closed = cli(*args[:-1])
    assert code == 0 and closed["appended"] is True, closed
    assert closed["settlement_progress"]["state"] == "settled"
    assert closed["settlement_progress"]["no_spend"] is True

    # The old Turn is settled: its guard defers to a fresh Turn, and the next
    # work is admitted again instead of the selection conflict.
    code, settled_guard = cli(*_guard(TURN))
    assert code == 0, settled_guard
    assert settled_guard["should_run"] is False
    assert settled_guard.get("unsettled_host_turn_recovery") is None
    assert "defer successor selection to a new turn" in json.dumps(settled_guard)
    code, fresh = cli(*_guard("next-real-turn"))
    assert code == 0 and fresh["normal_delivery_allowed"] is True, fresh
    assert fresh.get("unsettled_host_turn_recovery") is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_competing_owner_keeps_the_hold_without_a_claim_step(tmp_path, monkeypatch, capsys, provider):
    """An active lease owned by a different agent must not offer the claim step."""
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=False)
    _prepare_lost_generation(
        cli, reacquire_owner=PEER, reacquire_key="peer-takeover",
    )

    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    proof = debt["execution_loss"]
    assert proof["current_owner"] == PEER
    assert proof["unclaimed_original_active_lease"] is False
    assert debt["reason_code"] == "execution_loss_control_writer_required", debt
    assert not any("todo claim" in command for command in actions), actions


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_lease_expiring_after_the_packet_fails_the_bound_claim_closed(
    tmp_path, monkeypatch, capsys, provider,
):
    """A stale bound claim mutates nothing; a re-read packet completes the recovery."""
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=False)
    reacquired = _prepare_lost_generation(
        cli, reacquire_owner=OWNER, reacquire_key="wrapper-epoch-2",
    )
    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    claim_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=reacquired)

    # The lease lapses after the packet projected its command; the transport
    # clock observes the claim after the recorded expiry.
    after_expiry = datetime.fromisoformat(
        reacquired["expires_at"].replace("Z", "+00:00"),
    ).replace(microsecond=0) + timedelta(seconds=2)
    with monkeypatch.context() as clock:
        clock.setattr(local_authority, "now_local_iso",
                      lambda *, timespec=None: after_expiry.isoformat())
        code, denied = _run_claim(cli, claim_tokens)
    assert code != 0 and denied["ok"] is False, denied
    assert denied["error_code"] == "required_active_lease_mismatch", denied
    assert "fresh recovery packet" in str(denied.get("reason")), denied

    # Fail closed: the Todo stays unclaimed and the lease generation is intact.
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and not listed["todo"].get("claimed_by"), listed
    _assert_lease_unchanged(cli, reacquired)

    # Re-reading the original Turn recovery packet projects the same still-valid
    # generation, and that fresh command completes the documented sequence.
    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    fresh_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=reacquired)
    code, claimed = _run_claim(cli, fresh_tokens)
    assert code == 0, claimed
    after_claim = _assert_lease_unchanged(cli, reacquired)
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and listed["todo"]["claimed_by"] == OWNER, listed
    [preview_command] = [
        action for action in actions
        if "--execution-loss-closeout" in action and "--dry-run" in action
    ]
    preview_tokens = shlex.split(preview_command)
    args = preview_tokens[1:]
    args[args.index("<current-key>")] = after_claim["idempotency_key"]
    args[args.index("<current-version>")] = str(after_claim["version"])
    code, preview = cli(*args)
    assert code == 0 and preview["would_close_without_spend"] is True, preview
    code, closed = cli(*args[:-1])
    assert code == 0 and closed["appended"] is True, closed
    assert closed["settlement_progress"]["state"] == "settled"
    assert closed["settlement_progress"]["no_spend"] is True
    code, settled_guard = cli(*_guard(TURN))
    assert code == 0 and settled_guard["should_run"] is False, settled_guard
    assert settled_guard.get("unsettled_host_turn_recovery") is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_competing_takeover_fails_the_bound_claim_closed(tmp_path, monkeypatch, capsys, provider):
    """A takeover between packet and execution keeps every byte of state."""
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=False)
    reacquired = _prepare_lost_generation(
        cli, reacquire_owner=OWNER, reacquire_key="wrapper-epoch-2",
    )
    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    claim_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=reacquired)

    # A competitor takes the Todo's lease before the maintainer runs the command.
    code, released = cli("task-lease", "release", "--goal-id", GOAL, "--todo-id", TODO,
                         "--owner", OWNER, "--idempotency-key", reacquired["idempotency_key"],
                         "--expected-version", str(reacquired["version"]))
    assert code == 0, released
    taken = _acquire(cli, PEER, "competitor-takeover")
    assert taken["idempotency_key"] != reacquired["idempotency_key"]

    code, denied = _run_claim(cli, claim_tokens)
    assert code != 0 and denied["ok"] is False, denied
    assert denied["error_code"] == "required_active_lease_mismatch", denied

    # Fail closed: the Todo stays unclaimed and the competitor's generation is
    # exactly what the takeover wrote; the bound claim touched nothing.
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and not listed["todo"].get("claimed_by"), listed
    _assert_lease_unchanged(cli, taken)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_advanced_same_owner_generation_fails_the_bound_claim_closed(
    tmp_path, monkeypatch, capsys, provider,
):
    """Same owner, new generation: the stale binding must not claim across it.

    The packet observed one active generation; the wrapper's later re-acquire
    advanced it under the same owner. Only the canonical binding check can tell
    this apart from the lease-stable path, and it must fail closed: the stale
    packet's closeout proof no longer names the live generation.
    """
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=False)
    reacquired = _prepare_lost_generation(
        cli, reacquire_owner=OWNER, reacquire_key="wrapper-epoch-2",
    )
    debt, actions = _recovery_probe(cli)
    assert debt["repair"] == "execution_loss_closeout", debt
    claim_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=reacquired)

    # The wrapper re-acquires once more for the same owner before the claim runs.
    code, released = cli("task-lease", "release", "--goal-id", GOAL, "--todo-id", TODO,
                         "--owner", OWNER, "--idempotency-key", reacquired["idempotency_key"],
                         "--expected-version", str(reacquired["version"]))
    assert code == 0, released
    advanced = _acquire(cli, OWNER, "wrapper-epoch-3")
    assert advanced["lease_epoch"] > reacquired["lease_epoch"]

    code, denied = _run_claim(cli, claim_tokens)
    assert code != 0 and denied["ok"] is False, denied
    assert denied["error_code"] == "required_active_lease_mismatch", denied

    # Fail closed: the Todo stays unclaimed and the advanced generation keeps
    # its exact key, version and epoch.
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and not listed["todo"].get("claimed_by"), listed
    _assert_lease_unchanged(cli, advanced)

    # The fresh packet binds the advanced generation and its claim runs.
    debt, actions = _recovery_probe(cli)
    fresh_tokens = _bound_claim_tokens(actions, owner=OWNER, lease=advanced)
    code, claimed = _run_claim(cli, fresh_tokens)
    assert code == 0, claimed
    code, listed = cli("todo", "list", "--goal-id", GOAL, "--todo-id", TODO)
    assert code == 0 and listed["todo"]["claimed_by"] == OWNER, listed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_recorded_claim_reenters_the_guard_without_a_claim_step(tmp_path, monkeypatch, capsys, provider):
    """A recorded claim under the same active owner is not an execution loss."""
    cli = _fixture(tmp_path, monkeypatch, capsys, provider, claimed=True)
    original = _acquire(cli, OWNER, "wrapper-epoch-1")
    code, admitted = cli(*_guard(TURN))
    assert code == 0 and admitted["normal_delivery_allowed"] is True, admitted

    # Same-owner re-entry resumes through the fenced takeover, not a closeout.
    code, reentry = cli(*_guard(TURN))
    assert code == 0 and reentry["normal_delivery_allowed"] is True, reentry

    debt, actions = _recovery_probe(cli)
    assert debt["repair"] != "execution_loss_closeout", debt
    assert not any("todo claim" in command for command in actions), actions
    assert original["idempotency_key"]
