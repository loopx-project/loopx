"""Unit-scope checks for the managed-Turn spend-ceiling wiring."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from loopx.cli_commands.spend_ceiling_turn import (
    admit_turn_spend,
    estimate_from_args,
    host_launch_bound_from_args,
    host_started_from_payload,
    settle_or_release_turn_spend,
)
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.cli_commands.host_bound_capability import (
    HostBoundCapabilityUnavailable,
    argv_digest,
    launcher_profile_id,
    resolve_host_launcher,
)

GOAL_ID = "turn-spend-goal"
TURN_ID = "turn-fixture"


def _store(tmp_path: Path, rules: list[dict]) -> Path:
    """Configure each rule through the owning operation, as an operator would."""
    root = tmp_path / "runtime"
    index_path = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text("", encoding="utf-8")
    revision = 0
    for rule in rules:
        payload: dict = {
            "runtime_root": str(root),
            "goal_id": GOAL_ID,
            "operation": "configure",
            "execute": True,
            "unit": rule["unit"],
            "mode": rule["mode"],
            "window": rule["window"],
            "amount": rule["amount"],
            "unknown_spend": rule["unknown_spend"],
            "owner_reference": rule["owner_reference"],
            "expected_revision": revision,
        }
        if rule.get("agent_id"):
            payload["agent_id"] = rule["agent_id"]
        effect_runtime_result(
            "quota.spend_ceiling.manage", payload, retry_safe=False
        )
        revision += 1
    return root


def _rule(unit: str, *, mode: str = "hard", amount: float = 5) -> dict:
    return {
        "goal_id": GOAL_ID,
        "agent_id": None,
        "unit": unit,
        "mode": mode,
        "window": "24h",
        "amount": amount,
        "unknown_spend": "deny",
        "revision": 1,
        "owner_reference": "owner instruction",
    }


def _bound(unit: str, amount: float = 1) -> dict:
    return {
        "unit": unit,
        "amount": amount,
        "source": "host",
        "readback_id": "readback-1",
    }


def test_estimate_requires_a_unit() -> None:
    class Args:
        spend_estimate_amount = 100
        spend_estimate_unit = None

    with pytest.raises(ValueError):
        estimate_from_args(Args())


def test_estimate_rejects_non_positive_and_fractional_tokens() -> None:
    class Args:
        spend_estimate_amount = 0
        spend_estimate_unit = "tokens"

    with pytest.raises(ValueError):
        estimate_from_args(Args())

    Args.spend_estimate_amount = 1.5
    with pytest.raises(ValueError):
        estimate_from_args(Args())


def _declared_launcher(root: Path, *, argv: list[str], maximum: int = 100) -> Path:
    script = root / "host-launcher"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    (root / "host-launcher.loopx-host-bound.json").write_text(
        json.dumps({
            "schema_version": "loopx_host_bound_capability_v0",
            "launcher": str(script.resolve()),
            "argv_digest": argv_digest(argv),
            "hard_bound": [{"unit": "tokens", "max_amount": maximum}],
            "readback_field": "spend_launch_bound_readback",
        }),
        encoding="utf-8",
    )
    return script


def test_host_launch_bound_is_derived_from_the_turn_not_the_operator(
    tmp_path: Path,
) -> None:
    script = tmp_path / "host-launcher"
    argv = [str(script)]
    _declared_launcher(tmp_path, argv=argv)

    class Args:
        host = "generic-cli"
        host_hard_token_budget = 100

    bound = host_launch_bound_from_args(
        Args(), "turn-fixture", host_argv=argv, project_root=tmp_path,
    )
    # The capability is confirmed against this exact declared command before
    # any admission write; the returned bound carries only the Host readback.
    assert bound == {
        "unit": "tokens",
        "amount": 100,
        "source": "host-adapter:generic-cli",
        "readback_id": "host-spend-bound:turn-fixture",
        "launcher_profile": {
            "id": launcher_profile_id(script.resolve()),
            "unit": "tokens",
        },
    }

    Args.host = "codex-cli"
    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture", host_argv=argv, project_root=tmp_path,
        )

    Args.host = "generic-cli"
    Args.host_hard_token_budget = 0
    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture", host_argv=argv, project_root=tmp_path,
        )

    Args.host_hard_token_budget = 100
    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture", host_argv=None, project_root=tmp_path,
        )

    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture",
            host_argv=["python3", "-c", "print('no declaration')"],
            project_root=tmp_path,
        )


def test_host_launch_bound_is_bound_to_the_exact_declared_command(
    tmp_path: Path,
) -> None:
    script = tmp_path / "host-launcher"
    argv = [str(script)]
    _declared_launcher(tmp_path, argv=["host-launcher", "--other"], maximum=100)

    class Args:
        host = "generic-cli"
        host_hard_token_budget = 100

    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture", host_argv=argv, project_root=tmp_path,
        )

    _declared_launcher(tmp_path, argv=argv, maximum=99)
    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "turn-fixture", host_argv=argv, project_root=tmp_path,
        )


def test_host_launch_bound_requires_a_turn_instance(tmp_path: Path) -> None:
    script = tmp_path / "host-launcher"
    argv = [str(script)]
    _declared_launcher(tmp_path, argv=argv)

    class Args:
        host = "generic-cli"
        host_hard_token_budget = 100

    with pytest.raises(ValueError):
        host_launch_bound_from_args(
            Args(), "", host_argv=argv, project_root=tmp_path,
        )


def test_a_token_bound_against_a_usd_rule_is_a_typed_denial(
    tmp_path: Path,
) -> None:
    root = _store(tmp_path, [_rule("usd")])
    result = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=_bound("tokens", 100),
    )
    assert result["admitted"] is False
    assert result["decision"]["decision"] == "deny"
    assert result["decision"]["reason_code"] == "spend_launch_bound_unit_mismatch"
    assert result["reservation"] is None


def test_a_usd_bound_against_a_token_rule_is_a_typed_denial(
    tmp_path: Path,
) -> None:
    root = _store(tmp_path, [_rule("tokens", amount=1000)])
    result = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=_bound("usd", 1),
    )
    assert result["admitted"] is False
    assert result["decision"]["reason_code"] == "spend_launch_bound_unit_mismatch"
    assert result["reservation"] is None


def test_a_soft_rule_still_rejects_a_cross_unit_bound(
    tmp_path: Path,
) -> None:
    root = _store(tmp_path, [_rule("usd", mode="soft")])
    result = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=_bound("tokens", 100),
    )
    assert result["admitted"] is False
    assert result["decision"]["reason_code"] == "spend_launch_bound_unit_mismatch"
    assert result["reservation"] is None


def test_hard_rule_refuses_an_operator_estimate_alone(tmp_path: Path) -> None:
    root = _store(tmp_path, [_rule("tokens", amount=1000)])
    result = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID,
        advisory_estimate={"unit": "tokens", "amount": 100, "source": "operator_estimate"},
    )
    assert result["admitted"] is False
    assert result["decision"]["reason_code"] == "spend_launch_bound_unavailable"
    assert result["reservation"] is None


def test_soft_rule_keeps_the_operator_estimate_advisory(tmp_path: Path) -> None:
    root = _store(tmp_path, [_rule("tokens", mode="soft", amount=1000)])
    result = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID,
        advisory_estimate={"unit": "tokens", "amount": 100, "source": "operator_estimate"},
    )
    assert result["admitted"] is True
    assert result["reservation"]["state"] == "reserved"


def test_a_matching_bound_admits_and_replays_idempotently(
    tmp_path: Path,
) -> None:
    root = _store(tmp_path, [_rule("tokens", amount=1000)])
    first = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=_bound("tokens", 100),
    )
    assert first["admitted"] is True
    assert first["reservation"]["state"] == "reserved"
    assert first["replay"] is False
    again = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=_bound("tokens", 100),
    )
    assert again["admitted"] is True
    assert again["replay"] is True


def test_a_host_that_never_started_releases_the_hold(tmp_path: Path) -> None:
    root = _store(tmp_path, [_rule("tokens", mode="soft", amount=1000)])
    admitted = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=None,
    )
    assert admitted["admitted"] is True
    released = settle_or_release_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, host_started=False,
    )
    assert released is not None
    assert released["released"] is True
    assert released["reservation"]["state"] == "released"


def test_settlement_keeps_the_hold_until_run_usage_is_visible(
    tmp_path: Path,
) -> None:
    root = _store(tmp_path, [_rule("tokens", mode="soft", amount=1000)])
    admitted = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=None,
    )
    assert admitted["admitted"] is True
    settlement = settle_or_release_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, host_started=True,
    )
    assert settlement is not None
    assert settlement["settled"] is False
    assert settlement["reason"] == "run_usage_not_visible"


def test_host_launch_effect_is_authoritative_for_release() -> None:
    assert host_started_from_payload({"effects": {"host_invoked": False}}) is False
    assert host_started_from_payload({"effects": {"host_invoked": True}}) is True
    # An unreadable launch effect must retain the hold: releasing it could
    # expose spend the Host already incurred.
    assert host_started_from_payload({}) is True


def test_state_refresh_turn_identity_settles_the_reservation(tmp_path: Path) -> None:
    root = _store(tmp_path, [_rule("tokens", mode="soft", amount=1000)])
    admitted = admit_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, launch_bound=None,
    )
    assert admitted["admitted"] is True
    index_path = root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index_path.write_text(
        json.dumps({
            "goal_id": GOAL_ID,
            "turn_instance_id": TURN_ID,
            "generated_at": datetime.now(UTC).isoformat(),
            "usage": {
                "schema_version": "run_usage_v0",
                "measurement_kind": "absolute",
                "source_snapshot_id": "turn-settlement-fixture",
                "input_tokens": 7,
                "output_tokens": 5,
                "provider": "fixture",
                "model": "fixture-model",
            },
        }) + "\n",
        encoding="utf-8",
    )
    settlement = settle_or_release_turn_spend(
        runtime_root=root, goal_id=GOAL_ID, agent_id=None,
        turn_instance_id=TURN_ID, host_started=True,
    )
    assert settlement is not None
    assert settlement["settled"] is True
    assert settlement["reservation"]["actual"] == 12


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_launcher_resolution_matches_the_host_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relative PATH entry names a directory under the project, not the CLI."""
    project, caller = tmp_path / "project", tmp_path / "caller"
    expected = _executable(project / "tools" / "host-launcher")
    _executable(caller / "tools" / "host-launcher")
    monkeypatch.chdir(caller)
    monkeypatch.setenv("PATH", "tools")

    assert resolve_host_launcher(["host-launcher"], project_root=project) == (
        expected.resolve()
    )


def test_launcher_resolution_reads_an_empty_path_entry_as_the_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = _executable(tmp_path / "project" / "host-launcher")
    monkeypatch.setenv("PATH", "")
    assert resolve_host_launcher(
        ["host-launcher"], project_root=tmp_path / "project",
    ) == expected.resolve()
    monkeypatch.setenv("PATH", os.pathsep.join(["", "/usr/bin", "/bin"]))
    assert resolve_host_launcher(
        ["host-launcher"], project_root=tmp_path / "project",
    ) == expected.resolve()


def test_launcher_resolution_refuses_an_unknown_bare_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is assumed when no PATH entry resolves to a command file."""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(HostBoundCapabilityUnavailable):
        resolve_host_launcher(["host-launcher"], project_root=tmp_path)
