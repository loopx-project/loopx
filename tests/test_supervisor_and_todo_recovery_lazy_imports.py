from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _imported_after(code: str) -> set[str]:
    script = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"{code}\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(json.loads(proc.stdout))


def test_supervisor_and_todo_recovery_cli_defer_heavy_runtime_imports() -> None:
    modules = _imported_after(
        "import loopx.cli_commands.support_control_supervisor\n"
        "import loopx.cli_commands.todo_recovery\n"
    )
    deferred = {
        "loopx.agent_registry",
        "loopx.control_plane.agents.execution_facts",
        "loopx.control_plane.agents.management_projection",
        "loopx.control_plane.agents.supervisor",
        "loopx.control_plane.agents.supervisor_events",
        "loopx.control_plane.coordination.local_authority",
        "loopx.control_plane.todos.mutation_api",
        "loopx.history",
        "loopx.status",
    }
    assert deferred.isdisjoint(modules), sorted(deferred & modules)


def test_supervisor_cli_preserves_lazy_collect_agent_execution_facts_export() -> None:
    from loopx.cli_commands import support_control_supervisor

    assert callable(support_control_supervisor.collect_agent_execution_facts)


def test_supervisor_observe_reuses_status_run_history_without_presentation_projections(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import argparse

    from loopx import history as history_mod
    from loopx import status as status_mod
    from loopx.cli_commands import support_control_supervisor as sup_cli
    from loopx.control_plane.agents import supervisor as sup_mod

    status_calls: list[dict[str, object]] = []
    captured_evidence: list[dict[str, object]] = []
    printed: list[dict[str, object]] = []

    def fake_collect_status(**kwargs: object) -> dict[str, object]:
        status_calls.append(dict(kwargs))
        return {
            "ok": True,
            "run_history": {
                "ok": True,
                "goals": [
                    {
                        "id": "goal-demo",
                        "latest_runs": [
                            {
                                "goal_id": "goal-demo",
                                "agent_id": "peer-a",
                                "generated_at": "2026-12-20T00:00:00+00:00",
                                "classification": "advancement_completed",
                            }
                        ],
                    }
                ],
            },
        }

    def fail_collect_history(**kwargs: object) -> dict[str, object]:
        raise AssertionError(f"collect_history must not be called when status run_history is present: {kwargs}")

    def fake_packet(**kwargs: object) -> dict[str, object]:
        captured_evidence.append(dict(kwargs["evidence_logs"]))
        return {"ok": True, "schema_version": "supervisor_observation_v0", "peers": [], "warnings": []}

    monkeypatch.setattr(status_mod, "collect_status", fake_collect_status)
    monkeypatch.setattr(history_mod, "collect_history", fail_collect_history)
    monkeypatch.setattr(
        sup_cli,
        "_configured_supervisor",
        lambda **kwargs: ("sup-a", {"agent_id": "sup-a", "supervised_agents": ["peer-a"]}),
    )
    monkeypatch.setattr(history_mod, "load_registry", lambda _path: {"goals": []})
    monkeypatch.setattr(sup_mod, "build_supervisor_observation_packet", fake_packet)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text('{"goals": []}\n', encoding="utf-8")

    args = argparse.Namespace(
        command="supervisor-observe",
        goal_id="goal-demo",
        agent_id="sup-a",
        runtime_root=str(tmp_path),
        peer_offset=0,
        peer_order_digest=None,
    )
    rc = sup_cli.handle_supervisor_control_command(
        args,
        registry_path=registry_path,
        registry_was_supplied=True,
        print_payload=lambda payload, _fmt, _md: printed.append(payload),
        output_format=lambda _a: "json",
    )
    assert rc == 0, printed
    assert len(status_calls) == 1
    assert status_calls[0]["limit"] == 80
    assert status_calls[0]["include_presentation_projections"] is False
    assert len(captured_evidence) == 1
    assert captured_evidence[0]["peer-a"]["run_history_ref_count"] == 1
