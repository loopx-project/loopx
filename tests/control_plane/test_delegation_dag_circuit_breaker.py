"""End-to-end tests for transitive delegation DAG cycle and max_hop_depth circuit breaker."""

from __future__ import annotations

import hashlib
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.manager_context import deliver
from loopx.chat_store import ChatSessionStore
from loopx.cli import main as cli_main
from loopx.control_plane.collaboration.peers import read_inbox, request


def _make_brief(tmp_path: Path, purpose: str) -> dict[str, Any]:
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir(exist_ok=True)
    artifact = inputs_dir / "spec.txt"
    if not artifact.exists():
        artifact.write_text("bounded delegation test fixture\n", encoding="utf-8")
    return {
        "schema_version": "collaboration_brief_v0",
        "purpose": purpose,
        "context": "Verify fail-closed transitive delegation cycle and hop-depth circuit breakers.",
        "constraints": ["No side effects when breaker trips"],
        "inputs": [
            {
                "ref": "inputs/spec.txt",
                "description": "Fixture input",
                "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
            }
        ],
        "acceptance": ["Bounded acyclic delegation succeeds; cycles and over-depth hops fail closed"],
        "return_requirement": "Return verified delegation outcome",
    }


def _make_registry(
    tmp_path: Path,
    agents: list[str],
    *,
    max_delegation_hop_depth: Any = None,
) -> Path:
    coordination: dict[str, Any] = {"registered_agents": agents}
    if max_delegation_hop_depth is not None:
        coordination["max_delegation_hop_depth"] = max_delegation_hop_depth
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "delivery",
                        "repo": str(tmp_path),
                        "coordination": coordination,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return registry


def test_transitive_two_and_three_hop_cycles_fail_closed_with_zero_inbox_writes(
    tmp_path: Path,
) -> None:
    agents = ["agent-a", "agent-b", "agent-c"]
    registry = _make_registry(tmp_path, agents)
    brief = _make_brief(tmp_path, "Hop 1")

    r1 = request(tmp_path, registry, "delivery", "agent-a", "agent-b", "op-1", brief)
    assert r1["ok"] is True
    assert r1["delegation_dag"]["hop_depth"] == 1
    assert r1["delegation_dag"]["agent_chain"] == ["agent-a", "agent-b"]

    # 2-hop cycle A -> B -> A must trip fail-closed and write nothing to agent-a inbox.
    with pytest.raises(ValueError, match="delegation DAG cycle detected: agent-a -> agent-b -> agent-a"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-a",
            "op-cycle-2",
            _make_brief(tmp_path, "Cycle 2"),
            parent_request_id=r1["request_id"],
        )
    assert read_inbox(tmp_path, registry, "delivery", "agent-a")["items"] == []

    # Valid acyclic hop 2: B -> C.
    r2 = request(
        tmp_path,
        registry,
        "delivery",
        "agent-b",
        "agent-c",
        "op-2",
        _make_brief(tmp_path, "Hop 2"),
        parent_request_id=r1["request_id"],
    )
    assert r2["delegation_dag"]["hop_depth"] == 2
    assert r2["delegation_dag"]["agent_chain"] == ["agent-a", "agent-b", "agent-c"]

    # 3-hop cycle A -> B -> C -> A must trip fail-closed and write nothing to agent-a inbox.
    with pytest.raises(
        ValueError,
        match="delegation DAG cycle detected: agent-a -> agent-b -> agent-c -> agent-a",
    ):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-c",
            "agent-a",
            "op-cycle-3",
            _make_brief(tmp_path, "Cycle 3"),
            parent_request_id=r2["request_id"],
        )
    assert read_inbox(tmp_path, registry, "delivery", "agent-a")["items"] == []

    # Idempotent replay of the committed hop-2 operation remains clean.
    r2_replay = request(
        tmp_path,
        registry,
        "delivery",
        "agent-b",
        "agent-c",
        "op-2",
        _make_brief(tmp_path, "Hop 2"),
        parent_request_id=r1["request_id"],
    )
    assert r2_replay["replayed"] is True
    assert r2_replay["request_id"] == r2["request_id"]
    assert r2_replay["delegation_dag"] == r2["delegation_dag"]


def test_manager_rooted_cycle_and_default_max_hop_depth_breaker(tmp_path: Path) -> None:
    agents = ["agent-a", "agent-b", "agent-c", "agent-d", "agent-e", "agent-f"]
    registry = _make_registry(tmp_path, agents)
    brief = _make_brief(tmp_path, "Manager root request")

    store = ChatSessionStore(tmp_path)
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="fixture-dag",
        channel_id="manager",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="owner-dag-root",
        message="Delegate work down the chain.",
        origin="web",
    )
    root_receipt = deliver(
        tmp_path,
        registry,
        session=session,
        turn=turn,
        request={"goal_id": "delivery", "agent_id": "agent-a", "brief": brief},
    )
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        status="completing",
        response={"message": "Delegated", "context_handoff_receipt": root_receipt},
    )
    store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])

    # Peer hops 1..4 from manager-originated root: A -> B -> C -> D -> E all succeed.
    parent_id = root_receipt["request_id"]
    for idx, (src, dst) in enumerate(
        [
            ("agent-a", "agent-b"),
            ("agent-b", "agent-c"),
            ("agent-c", "agent-d"),
            ("agent-d", "agent-e"),
        ],
        start=1,
    ):
        res = request(
            tmp_path,
            registry,
            "delivery",
            src,
            dst,
            f"chain-op-{idx}",
            _make_brief(tmp_path, f"Hop {idx}"),
            parent_request_id=parent_id,
        )
        assert res["delegation_dag"]["hop_depth"] == idx
        assert res["delegation_dag"]["max_hop_depth"] == 4
        parent_id = res["request_id"]

    # Back-edge to manager-originated root agent-a fails closed as a cycle.
    with pytest.raises(
        ValueError,
        match="delegation DAG cycle detected: agent-a -> agent-b -> agent-c -> agent-d -> agent-e -> agent-a",
    ):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-e",
            "agent-a",
            "chain-op-cycle",
            _make_brief(tmp_path, "Back-edge to root"),
            parent_request_id=parent_id,
        )

    # Hop 5 to a fresh agent-f trips the default max_hop_depth=4 circuit breaker.
    with pytest.raises(ValueError, match="delegation hop depth 5 exceeds max_hop_depth 4"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-e",
            "agent-f",
            "chain-op-5",
            _make_brief(tmp_path, "Hop 5 exceeds default"),
            parent_request_id=parent_id,
        )
    assert read_inbox(tmp_path, registry, "delivery", "agent-f")["items"] == []


def test_goal_configured_max_hop_depth_and_cli_surface(tmp_path: Path) -> None:
    agents = ["agent-a", "agent-b", "agent-c", "agent-d"]
    registry = _make_registry(tmp_path, agents, max_delegation_hop_depth=2)
    brief_path = tmp_path / "brief.json"
    brief_path.write_text(json.dumps(_make_brief(tmp_path, "CLI hop")), encoding="utf-8")

    def run_cli(*extra: str) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        err = io.StringIO()
        argv = [
            "--runtime-root",
            str(tmp_path),
            "--registry",
            str(registry),
            "--format",
            "json",
            "manager-inbox",
            "request",
            "--goal-id",
            "delivery",
            *extra,
        ]
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = cli_main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        text = out.getvalue().strip() or err.getvalue().strip()
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {"raw": text}
        return code, payload

    c1, p1 = run_cli(
        "--agent-id", "agent-a",
        "--peer-agent-id", "agent-b",
        "--operation-id", "cli-op-1",
        "--brief-file", str(brief_path),
    )
    assert c1 == 0 and p1["ok"] is True
    assert p1["delegation_dag"]["max_hop_depth"] == 2

    c2, p2 = run_cli(
        "--agent-id", "agent-b",
        "--peer-agent-id", "agent-c",
        "--operation-id", "cli-op-2",
        "--brief-file", str(brief_path),
        "--parent-request-id", p1["request_id"],
    )
    assert c2 == 0 and p2["ok"] is True
    assert p2["delegation_dag"]["hop_depth"] == 2

    # Hop 3 via CLI trips Goal-configured max_delegation_hop_depth=2 fail-closed.
    c3, p3 = run_cli(
        "--agent-id", "agent-c",
        "--peer-agent-id", "agent-d",
        "--operation-id", "cli-op-3",
        "--brief-file", str(brief_path),
        "--parent-request-id", p2["request_id"],
    )
    assert c3 != 0
    assert "exceeds max_hop_depth 2" in json.dumps(p3)
    assert read_inbox(tmp_path, registry, "delivery", "agent-d")["items"] == []


def test_invalid_goal_max_hop_depth_config_fails_closed(tmp_path: Path) -> None:
    registry = _make_registry(tmp_path, ["agent-a", "agent-b"], max_delegation_hop_depth=0)
    with pytest.raises(ValueError, match="max_hop_depth must be an integer"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-a",
            "agent-b",
            "op-bad-cfg",
            _make_brief(tmp_path, "Bad config"),
        )


def test_tightened_max_hop_depth_preserves_idempotent_replay_and_rejects_new_or_conflicting(
    tmp_path: Path,
) -> None:
    agents = ["agent-a", "agent-b", "agent-c", "agent-d"]
    registry = _make_registry(tmp_path, agents, max_delegation_hop_depth=2)
    hop1_brief = _make_brief(tmp_path, "Hop 1")
    hop2_brief = _make_brief(tmp_path, "Hop 2")

    r1 = request(tmp_path, registry, "delivery", "agent-a", "agent-b", "op-1", hop1_brief)
    r2 = request(
        tmp_path,
        registry,
        "delivery",
        "agent-b",
        "agent-c",
        "op-2",
        hop2_brief,
        parent_request_id=r1["request_id"],
    )
    assert r2["ok"] is True
    assert r2["replayed"] is False
    assert r2["delegation_dag"]["hop_depth"] == 2
    assert r2["delegation_dag"]["max_hop_depth"] == 2

    # Tighten the Goal's max_delegation_hop_depth ceiling from 2 to 1.
    _make_registry(tmp_path, agents, max_delegation_hop_depth=1)

    # Identical retry of the already-committed hop-2 operation recovers its original receipt.
    r2_replay = request(
        tmp_path,
        registry,
        "delivery",
        "agent-b",
        "agent-c",
        "op-2",
        hop2_brief,
        parent_request_id=r1["request_id"],
    )
    assert r2_replay["ok"] is True
    assert r2_replay["replayed"] is True
    assert r2_replay["request_id"] == r2["request_id"]
    assert r2_replay["delegation_dag"]["admitted"] is True
    assert r2_replay["delegation_dag"]["hop_depth"] == 2
    assert r2_replay["delegation_dag"]["max_hop_depth"] == 1
    c_items = read_inbox(tmp_path, registry, "delivery", "agent-c")["items"]
    assert [item["request_id"] for item in c_items] == [r2["request_id"]]

    # A new hop-2 operation (different operation_id) is rejected under the tightened ceiling.
    with pytest.raises(ValueError, match="delegation hop depth 2 exceeds max_hop_depth 1"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-c",
            "op-2-new",
            hop2_brief,
            parent_request_id=r1["request_id"],
        )
    with pytest.raises(ValueError, match="delegation hop depth 2 exceeds max_hop_depth 1"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-d",
            "op-2-other-target",
            hop2_brief,
            parent_request_id=r1["request_id"],
        )
    assert [
        item["request_id"]
        for item in read_inbox(tmp_path, registry, "delivery", "agent-c")["items"]
    ] == [r2["request_id"]]
    assert read_inbox(tmp_path, registry, "delivery", "agent-d")["items"] == []

    # Same operation_id with mismatched payload, target, or parent still fails closed.
    with pytest.raises(ValueError, match="identity conflict"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-c",
            "op-2",
            _make_brief(tmp_path, "Hop 2 mutated"),
            parent_request_id=r1["request_id"],
        )
    with pytest.raises(ValueError, match="identity conflict"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-d",
            "op-2",
            hop2_brief,
            parent_request_id=r1["request_id"],
        )
    with pytest.raises(ValueError, match="identity conflict"):
        request(
            tmp_path,
            registry,
            "delivery",
            "agent-b",
            "agent-c",
            "op-2",
            hop2_brief,
            parent_request_id=None,
        )
    assert [
        item["request_id"]
        for item in read_inbox(tmp_path, registry, "delivery", "agent-c")["items"]
    ] == [r2["request_id"]]
    assert read_inbox(tmp_path, registry, "delivery", "agent-d")["items"] == []
