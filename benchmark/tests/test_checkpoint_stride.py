"""A warm stride experiment changes only one verified receiver, once."""
from __future__ import annotations

import hashlib
import json
import time
from types import SimpleNamespace

import pytest

from benchmark.runtime import sforge_warm_start as warm


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    registry = tmp_path / "registry.json"
    source = tmp_path / "sealed.json"
    payload = {"common_runtime_root": str(tmp_path), "goals": [{"id": "sample",
        "repo": str(tmp_path), "coordination": {"registered_agents": ["runner"]},
        "execution_profile": {"replan_after_effective_turns": 6, "planning_horizon_goal": True}}]}
    source.write_text(json.dumps(payload))
    registry.write_bytes(source.read_bytes())
    monkeypatch.setattr(warm, "_REGISTRY", str(registry))
    monkeypatch.setattr(warm, "_LOOPX_RUNTIME", str(tmp_path))
    monkeypatch.setattr(warm, "_CONTROL", str(tmp_path))
    monkeypatch.setattr(warm, "_loopx_components", lambda *a: [None, ("registry", source, registry)])
    metadata = {"loopx_state": {"registry_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}}
    (tmp_path / "checkpoint.json").write_text(json.dumps({"point_metadata": metadata}))
    env = dict(LOOPX_REGISTRY=str(registry), LOOPX_RUNTIME_ROOT=str(tmp_path), LOOPX_PROJECT=str(tmp_path),
               LOOPX_GOAL_ID="sample", LOOPX_AGENT_ID="runner", CODEX_HOME=str(tmp_path),
               LOOPX_SHARED_SKILLS=str(tmp_path))
    native = dict(session_id="fork", session_binding_admitted=True, history_verified=True)
    monkeypatch.setattr(warm, "admit_warm_session", lambda *_: native.copy())
    monkeypatch.setattr(warm, "_prepare_native_skills", lambda *_: None)
    declaration = dict(root=str(tmp_path), sha256="a" * 64, goal_id="sample", agent_id="runner",
                       stride_from_turns=6, normal_cadence=2, deadline_epoch=int(time.time()) + 120)
    return SimpleNamespace(registry=registry, source=source, declaration=declaration, native=native,
                           run=lambda: warm.prepare_context(env, declaration))


def test_stride_changes_after_binding_and_reuses_receipt(receiver):
    r = receiver
    r.native["session_binding_admitted"] = False
    with pytest.raises(ValueError):
        r.run()
    assert r.registry.read_bytes() == r.source.read_bytes()
    r.native["session_binding_admitted"] = True
    receipt = r.run()["stride"]
    assert (receipt["from_turns"], receipt["to_turns"]) == (6, 2)
    restored = json.loads(r.registry.read_bytes())["goals"][0]
    assert restored["execution_profile"]["replan_after_effective_turns"] == 2
    assert restored["execution_profile"]["planning_horizon_goal"] is True
    mtime = r.registry.stat().st_mtime_ns
    assert r.run()["stride"] == receipt and r.registry.stat().st_mtime_ns == mtime
    r.native["session_id"] = "another-fork"
    with pytest.raises(ValueError):
        r.run()
    r.native["session_id"] = "fork"
    r.registry.write_bytes(r.source.read_bytes())
    with pytest.raises(ValueError):
        r.run()
    assert r.registry.read_bytes() == r.source.read_bytes()


@pytest.mark.parametrize("change", [
    {"stride_from_turns": 3}, {"stride_from_turns": True}, {"normal_cadence": False},
    {"normal_cadence": 7}, {"fresh_replan": True}, {"destination_config": "other"},
    {"deadline_epoch": 1},
])
def test_wrong_source_or_mixed_treatment_preserves_original(receiver, change):
    receiver.declaration.update(change)
    with pytest.raises(ValueError):
        receiver.run()
    assert receiver.registry.read_bytes() == receiver.source.read_bytes()


def test_no_implicit_change_and_explicit_control_is_read_only(receiver):
    r = receiver
    del r.declaration["stride_from_turns"]
    assert "stride" not in r.run()
    r.declaration.update(stride_from_turns=6, normal_cadence=6)
    result = r.run()["stride"]
    assert result["from_turns"] == result["to_turns"] == 6
    assert r.registry.read_bytes() == r.source.read_bytes()
    r.declaration["normal_cadence"] = 2
    with pytest.raises(ValueError):
        r.run()


def test_unreceipted_destination_is_never_adopted(receiver):
    r = receiver
    r.registry.write_text(r.source.read_text().replace("turns\": 6", "turns\": 2"))
    with pytest.raises(ValueError):
        r.run()


def test_interrupted_commit_recovers_without_reapplying(receiver, monkeypatch):
    from loopx import file_lock
    original = file_lock.write_json_atomic

    def interrupt(path, payload, **kwargs):
        if path.name == "checkpoint-stride.json" and "registry_sha256" in payload:
            raise InterruptedError
        return original(path, payload, **kwargs)

    r = receiver
    with monkeypatch.context() as ctx:
        ctx.setattr(file_lock, "write_json_atomic", interrupt)
        with pytest.raises(InterruptedError):
            r.run()
    raw = r.registry.read_bytes()
    assert json.loads(raw)["goals"][0]["execution_profile"]["replan_after_effective_turns"] == 2
    mtime = r.registry.stat().st_mtime_ns
    assert r.run()["stride"]["registry_sha256"] == hashlib.sha256(raw).hexdigest()
    assert r.registry.stat().st_mtime_ns == mtime
    del r.declaration["stride_from_turns"]
    with pytest.raises(ValueError):
        r.run()


@pytest.mark.parametrize("args", [[], ["--replan-after-turns", "2"], ["--restore-fresh-replan"]])
def test_cold_stride_option_rejected_before_reserving_attempt(tmp_path, args, capsys):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from benchmark.edgebench import run
    with pytest.raises(SystemExit):
        run.main(["--task", "sample", "--tasks-dir", str(tmp_path), "--log-dir", str(tmp_path),
                  "--run-id", "new", "--worker", "heartbeat-explore", "--model", "fixture",
                  "--effort", "high", "--judge-url", "http://localhost:1",
                  "--restore-stride-from-turns", "6", *args])
    assert "Stride comparison requires" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("case", ["ok", "wrong-fork", "unchanged", "wrong-horizon"])
def test_worker_checks_source_then_binding_then_live_stride_before_login(tmp_path, monkeypatch, case):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import SForgeWorker, BenchmarkCodex

    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(tmp_path / "unused"))
    start = SimpleNamespace(stride_from_turns=6, normal_cadence=2, verify=lambda _: None, sha256="a" * 64)
    worker = SForgeWorker(SForgeConfig(agent_model="fixture", agent_effort="xhigh"),
        profile="heartbeat-resume", cwd=str(tmp_path), task_entry="loopx-planned",
        replan_after_turns=2, planning_horizon_goal=True, warm_start=start)
    events = []

    class Phase(BenchmarkCodex):
        def __init__(self):
            self.goal_id = "sample"
            self.replan_after_turns = 2
            self.planning_horizon_goal = True
            self.execution = worker.execution

        async def _loopx(self, env, args, *, cwd):
            assert args == ["configure-goal", "--goal-id", "sample"]
            turns = 2 if "bind" in events and case != "unchanged" else 6
            events.append(turns)
            return {"after": {"execution_profile": {"replan_after_effective_turns": turns,
                                                     "planning_horizon_goal": case != "wrong-horizon"}}}

        async def _write_task_document(self, env, prompt):
            events.append("document")

    class BeforeLogin(Exception):
        pass

    async def read(command):
        return SimpleNamespace(stdout="synthetic task", return_code=0)

    async def login(*args):
        raise BeforeLogin

    def bind(action):
        assert action == "context"
        events.append("bind")
        return {"session": {"session_id": "clone"}, "stride": {
            "checkpoint_sha256": start.sha256, "from_turns": 6, "to_turns": 2,
            "session_id": "foreign" if case == "wrong-fork" else "clone"}}

    worker.environment = SimpleNamespace(exec=read, upload_file=login)
    worker.runtime = Phase()
    monkeypatch.setattr(worker, "_warm_command", bind)
    with pytest.raises(BeforeLogin if case == "ok" else RuntimeError):
        worker.format_run_cmd("prompt")
    assert events == {"ok": [6, "document", "bind", 2], "wrong-fork": [6, "document", "bind"],
                      "unchanged": [6, "document", "bind", 6], "wrong-horizon": [6]}[case]
