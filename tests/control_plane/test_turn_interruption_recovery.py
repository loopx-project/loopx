"""Synthetic export repair through the real CLI and providers, with SIGKILL/restart.

The Codex executable is an injected deterministic recorder, not a real model.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import signal
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import platform
import subprocess
import sys
import time

import pytest

from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
)
from tests.control_plane.turn_interruption_oracle import (
    INPUT_CSV,
    REQUIREMENT,
    assert_export,
    assert_host_stopped,
    assert_turn_observations,
    jsonl_rows,
    settlement_observations,
    spend_records,
)
from loopx.bootstrap import merge_goal
from loopx.control_plane.goals.activation_service import set_goal_activation_state
from loopx.control_plane.goals.deletion_service import delete_stopped_goal
from loopx.control_plane.projects.registry_codec import project_registry_transaction
from loopx.control_plane.quota.turn_envelope import (
    COMPLETE_TURN_PLAN_SCHEMA_VERSION,
    LOOPX_TURN_PLAN_SCHEMA_VERSION,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")

ROOT = Path(__file__).resolve().parents[2]
# At each physical cut: writeback runs, debit runs, writeback receipts, debit receipts.
NATIVE = ("revoked_native_before", "revoked_native_after", "revoked_native_quota",
          "revoked_native_resume", "revoked_native_member", "revoked_native_rejoin",
          "revoked_native_remove_row", "revoked_native_remove_registry")
CUTS = {
    "intent": (0, 0, 0, 0),
    "tool": (0, 0, 0, 0),
    "result": (0, 0, 0, 0),
    "writeback_before_effect": (0, 0, 0, 0),
    "writeback_run_only": (1, 0, 0, 0),
    "writeback": (1, 0, 1, 0),
    "spend_before_effect": (1, 0, 1, 0),
    "spend_native_prepared": (1, 0, 1, 0),
    "spend_native_indexed": (1, 1, 1, 0),
    "spend_run_only": (1, 1, 1, 0),
    "spend": (1, 1, 1, 1),
    "receipt": (1, 1, 1, 1),
}
RETIRED = {
    "revoked": "result",
    "retired_writeback": "writeback",
    "retired_spend": "spend_run_only",
    "retired_receipt": "receipt",
}
# Pause a live process, commit revocation through the registry writer and
# continue the same attempt. Writeback rechecks Stop inside the registry
# fence. A debit already admitted for a committed write can still finish.
LIVE_REVOKE = {
    "revoked_before_write": ("before_prepare", 0, 0),
    "revoked_after_write_admission": ("writeback_before_effect", 0, 0),
    "revoked_publish_first": ("spend_before_effect", 1, 1),
    "revoked_after_spend_admission": ("spend_before_effect", 1, 1),
}
ABA = {
    "revoked_delete_first": ("writeback_before_effect", True),
    "revoked_resume": ("before_prepare", False),
    "revoked_recreate": ("before_prepare", True),
    "revoked_resume_retry": ("writeback_before_effect", False),
    "revoked_recreate_retry": ("writeback_before_effect", True),
}
RECOVERY_CHAIN = "recovery_chain_writeback_then_spend_run_only_then_commit"
MEMBER_REJOIN = {
    "revoked_peer_writeback": "writeback_before_effect",
    "revoked_peer_spend": "spend_before_effect",
    "revoked_peer_retry": "writeback_before_effect",
}
RESTORE_AT = {
    RECOVERY_CHAIN: "writeback_run_only",
    **{case: cut for case, (cut, _) in ABA.items()},
    **{case: cut for case, (cut, _, _) in LIVE_REVOKE.items()},
    "revoked_kill_publisher": "spend_before_effect",
    "revoked_missing_generation": "writeback_before_effect",
    **RETIRED,
    **MEMBER_REJOIN,
    "revoked_retry": "writeback_before_effect",
    "writeback_receipt_only": "writeback",
    "spend_receipt_only": "spend",
    "spend_native_repair": "spend_native_prepared",
    "writeback_wrong_turn": "writeback",
    "spend_wrong_turn": "spend",
    "writeback_wrong_turn_no_receipt": "writeback_run_only",
    "spend_wrong_turn_no_receipt": "spend_run_only",
    "writeback_wrong_ref_no_receipt": "writeback_run_only",
    "writeback_wrong_work_item_no_receipt": "writeback_run_only",
    "spend_wrong_ref_no_receipt": "spend_run_only",
}
BOUNDARIES = (*CUTS, *RESTORE_AT, "revoked_detached")

# Independent downstream: append EVERY received operation, deliberately no dedup.
SERVICE = """import json,os,sqlite3,sys
from pathlib import Path
db,fifo,ready=sys.argv[1:]
with sqlite3.connect(db) as c: c.execute("CREATE TABLE operations(sequence INTEGER PRIMARY KEY, body TEXT)")
os.mkfifo(fifo)
stream=os.fdopen(os.open(fifo,os.O_RDWR),'r')
Path(ready).touch()
for line in stream:
 request=json.loads(line)
 with sqlite3.connect(db) as c: c.execute("INSERT INTO operations(body) VALUES(?)",(request['body'],))
 Path(request['ack']).touch()
"""

def wait_for(path: Path, process: subprocess.Popen, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    while not path.exists():
        assert process.poll() is None, (
            f"process exited before {path.name}: {process.returncode}"
        )
        assert time.monotonic() < deadline, f"no {path.name} within {seconds}s"
        time.sleep(0.02)


@contextmanager
def partial_business_record(runtime: Path, goal: str, step: str, boundary: str):
    """Keep the original receipt while a business record is missing or names another Turn."""
    index = runtime / "goals" / goal / "runs" / "index.jsonl"
    original = index.read_bytes()
    rows = jsonl_rows(index)
    missing, = [row for row in rows if (row["classification"] == "quota_slot_spent") == (step == "spend")]
    if "_wrong_" in boundary:
        partial = json.loads(original.splitlines()[rows.index(missing)])
        if "_wrong_ref" in boundary:
            suffix = "quota_spend" if step == "spend" else "durable_writeback"
            partial["effect_ref"] = "synthetic-other#" + suffix
        elif "_wrong_work_item" in boundary:
            partial["delivery_outcome"] = "outcome_gap"
            partial["progress_observation"] = {
                "schema_version": "typed_progress_observation_v0",
                "result_class": "blocked",
                "work_item_id": "synthetic-other",
                "blocker_id": "synthetic-blocker",
                "evidence_ids": ["synthetic-evidence"],
            }
        elif step == "writeback":
            partial["settlement_identity"]["turn_instance_id"] = "synthetic-other"
        else:
            partial["turn_instance_id"] = "synthetic-other"
        visible = [partial if row is missing else row for row in rows]
    else:
        visible = [row for row in rows if row is not missing]
    artifacts = []
    for field in ("json_path", "markdown_path"):
        path = Path(missing[field])
        assert path.parent == index.parent
        saved = path.with_suffix(path.suffix + ".detached")
        path.rename(saved)
        artifacts.append((path, saved))
    index.write_text("".join(json.dumps(row) + "\n" for row in visible))
    try:
        yield
        assert jsonl_rows(index) == visible
        assert all(not path.exists() for path, _ in artifacts)
    finally:
        for path, saved in artifacts:
            saved.rename(path)
        index.write_bytes(original)


def fixture_module():
    path = ROOT / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("interruption_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def export_host(tmp_path, monkeypatch):
    from loopx.hosts.oar_client import OarSessionClient

    # The CLI can die by design. Keep the daemon handle in pytest so teardown
    # never needs to rediscover a PID or start a replacement to shut it down.
    directory = tmp_path / "oar-host"
    monkeypatch.setenv("LOOPX_OAR_HOST_DIR", str(directory))
    monkeypatch.delenv("LOOPX_OAR_SESSIONS_DB", raising=False)
    monkeypatch.delenv("LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR", raising=False)
    client = OarSessionClient(runtime_dir=directory)
    try:
        yield client
    finally:
        client.terminate_contained_processes()


def rejoin_member(registry):
    original, = json.loads(registry.read_text())["goals"]
    members = original["coordination"]["registered_agents"]
    assert len(members) == 1
    for agents in ([], members):
        with project_registry_transaction(registry, operation="test_member_rejoin") as tx:
            payload = tx.payload_copy()
            payload["goals"][0]["coordination"]["registered_agents"] = agents
            assert tx.commit(payload)


def cycle_authority(registry, runtime, goal_id, *, recreate):
    original, = json.loads(registry.read_text())["goals"]

    def change(state):
        result = set_goal_activation_state(
            registry_path=registry, runtime_root_override=str(runtime),
            goal_id=goal_id, state=state, actor_kind="owner",
            reason="Exercise Turn authority generation", execute=True,
        )
        assert result["written"] and result["readback"]["verified"]

    change("stopped")
    if not recreate:
        change("active")
        return
    recreate_stopped(registry, goal_id, original)


@pytest.fixture(scope="module")
def native_observations():
    """Replay the observed ledger result in the pinned Lean job, once per module."""
    observations = {}
    yield observations
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") != "1":
        return
    assert set(observations) == {(provider, cut) for provider in ("file", "sqlite") for cut in NATIVE}
    checks = ["open CrashRecovery.NativeHandoff"]
    for (provider, cut), (ops, count) in observations.items():
        # Only the synthetic schedule and actual ledger count enter Lean.
        checks.append(f"-- {provider} {cut}\nexample : "
                      f"([{ops}].foldl run {{}}).written.toNat = {count} := by decide")
    model = (ROOT / "regression" / "CrashRecovery.lean").read_text()
    subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True,
                   input=model + "\n" + "\n".join(checks), text=True, timeout=90)


def native_handoff(root, process, registry, runtime, goal_id, boundary):
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import exclusive_mutation_file_lock
    from loopx.project_uninstall import _removal_scope

    def replace_registration(remove_file):
        # Only the synthetic fixture's private registry participates.
        assert registry.resolve().is_relative_to(root.resolve())
        assert runtime.resolve().is_relative_to(root.resolve())
        with _removal_scope(registry, runtime, {goal_id}):
            with project_registry_transaction(registry, operation="test_remove") as tx:
                empty = tx.payload_copy()
                empty["goals"] = []
                assert (tx.remove() if remove_file else tx.commit(empty))
        with project_registry_transaction(registry, operation="test_recreate", create=lambda: empty) as tx:
            restored = tx.payload_copy()
            restored["goals"] = [original]
            assert tx.commit(restored)
        assert json.loads(registry.read_text())["goals"] == [original]

    def remove_member():
        with project_registry_transaction(registry, operation="test_remove_member") as tx:
            payload = tx.payload_copy()
            agents = payload["goals"][0]["coordination"]["registered_agents"]
            assert len(agents) == 1
            agents.clear()
            return tx.commit(payload)

    def restore_member():
        with project_registry_transaction(registry, operation="test_restore_member") as tx:
            payload = tx.payload_copy()
            members = original["coordination"]["registered_agents"]
            payload["goals"][0]["coordination"]["registered_agents"] = members
            assert tx.commit(payload)
        assert json.loads(registry.read_text())["goals"][0]["coordination"]["registered_agents"] == members

    def activate(state):
        result = set_goal_activation_state(
            registry_path=registry, runtime_root_override=str(runtime),
            goal_id=goal_id, state=state, actor_kind="owner",
            reason="Native handoff ordering", execute=True,
        )
        assert result["written"] and result["readback"]["verified"]

    def reduce_limit():
        with project_registry_transaction(registry, operation="test_reduce_limit") as tx:
            payload = tx.payload_copy()
            payload["goals"][0].setdefault("quota", {})["allowed_slots"] = 0
            return tx.commit(payload)

    _, status = os.waitpid(process.pid, os.WUNTRACED)
    assert os.WIFSTOPPED(status)
    original, = json.loads(registry.read_text())["goals"]
    if boundary != "revoked_native_after":
        process.kill()
        process.wait(timeout=10)
        if boundary in {"revoked_native_member", "revoked_native_rejoin"}:
            assert remove_member()
            edit = ".removeMember"
            if boundary == "revoked_native_rejoin":
                restore_member()
                edit += ", .addMember"
        elif boundary == "revoked_native_resume":
            activate("stopped")
            activate("active")
            edit = ".stop, .resume"
        elif boundary == "revoked_native_quota":
            assert reduce_limit()
            edit = ".reconfigure"
        elif boundary in {"revoked_native_remove_row", "revoked_native_remove_registry"}:
            replace_registration(boundary == "revoked_native_remove_registry")
            edit = ".delete"
        else:
            cycle_authority(registry, runtime, goal_id, recreate=True)
            edit = ".stop, .delete"
        ops = f"Op.parentExit, {edit}, .claim, .commit"
        (root / "go").touch()
    else:
        index = runtime / "goals" / goal_id / "runs" / "index.jsonl"
        with exclusive_mutation_file_lock(index):
            (root / "go").touch()
            target = guard_path(registry, goal_id)
            deadline = time.monotonic() + 10
            while not list(target.parent.glob(target.name + "*.claim.*")):
                assert time.monotonic() < deadline, "no native claim"
                time.sleep(0.01)
            process.kill()
            process.wait(timeout=10)
            registered = registry.read_bytes()
            for remove_file in (False, True):
                with pytest.raises(ValueError, match="settlement is in flight"):
                    replace_registration(remove_file)
            assert registry.read_bytes() == registered
            activate("stopped")
            prior = registry.read_bytes()
            with pytest.raises(ValueError, match="settlement is in flight"):
                remove_member()
            with pytest.raises(ValueError, match="settlement is in flight"):
                activate("active")
            with pytest.raises(ValueError, match="settlement is in flight"):
                reduce_limit()
            assert registry.read_bytes() == prior
            with pytest.raises(ValueError, match="settlement is in flight"):
                delete_stopped_goal(registry_path=registry, goal_id=goal_id, execute=True)
            assert registry.read_bytes() == prior
            assert not (root / "native").exists()
            ops = "Op.claim, .parentExit, .stop, .removeMember, .resume, .reconfigure, .delete, .commit"
    deadline = time.monotonic() + 15
    while not (root / "native").exists():
        assert time.monotonic() < deadline, "native writer did not finish"
        time.sleep(0.02)
    result = (root / "native").read_text()
    rows = spend_records(runtime, goal_id)
    if boundary != "revoked_native_after":
        assert result == "quota_source_admission_expired"
        assert not rows
    else:
        assert result == "written"
        assert len(rows) == 1
        activate("active")
        assert remove_member()
        restore_member()
        ops += ", .resume, .removeMember, .addMember"
        assert spend_records(runtime, goal_id) == rows
        activate("stopped")
        assert reduce_limit()
        assert json.loads(registry.read_text())["goals"][0]["quota"]["allowed_slots"] == 0
        recreate_stopped(registry, goal_id, original)
        assert spend_records(runtime, goal_id) == rows
    return ops, len(rows)


def recreate_stopped(registry, goal_id, original):
    assert delete_stopped_goal(registry_path=registry, goal_id=goal_id, execute=True)["ok"]
    # Reuse even the exact original row through the bootstrap merge and writer.
    with project_registry_transaction(registry, operation="test_recreate") as tx:
        restored, action = merge_goal(tx.payload_copy(), original, force=False)
        assert action == "appended" and tx.commit(restored)


def test_spend_run_only_rejects_single_row_with_wrong_amount_or_identity(tmp_path):
    path = tmp_path / "debit.json"
    identity = dict(goal_id="g", agent_id="a", todo_id="t", turn_instance_id="r", effect_id="e")
    plan = {"transaction": {"turn_key": "k", "settlement_plan": {"identity": identity}}}
    ref = "e#quota_spend"
    row = dict(goal_id="g", agent_id="a", classification="quota_slot_spent", json_path=str(path),
               effect_ref=ref, quota_spend_commit={"effect_id": ref, "request_digest": "original"})
    call = dict(step="spend", rows=[row], requested_slots=2)
    observed = dict(host_launches=[], runs=[row], provider_io=[call], receipts=[])

    def check(**changes):
        event = dict(agent_id="a", event_type="quota_slot_spent", effect_ref=ref, slots=2)
        path.write_text(json.dumps({**row, "quota_event": {**event, **changes}}))
        assert_turn_observations(observed, plan, host=0, writebacks=0, debits=1,
                                 writeback_receipts=0, debit_receipts=0)

    check()
    for mismatch in (dict(slots=1), dict(slots=3), dict(effect_ref="other#quota_spend"),
                     dict(agent_id="other"), dict(todo_id="other"),
                     dict(settlement_identity={**identity, "turn_instance_id": "other"})):
        with pytest.raises(AssertionError):
            check(**mismatch)


def recovery_authority(runtime, goal_id):
    from loopx.control_plane.todos.goal_todo_projection import project_todo_read

    read = project_todo_read({
        "kind": "canonical_fields",
        "source": {"runtime_root": str(runtime), "goal_id": goal_id},
        "observed_at": 1, "evaluated_at": "1970-01-01T00:00:01Z",
    })
    return read["canonical"], read["fields"]["agent_todos"]["items"]


def refine_during_recovery(tmp_path, runtime, registry, f, prior, key, description):
    from loopx.control_plane.testing.canary_harness import run_json_cli_result

    document = tmp_path / "additional-requirement.json"
    document.write_text(json.dumps({
        "outcome_id": key, "owner_agent_id": f.AGENT_ID,
        "objective": "Keep exports portable",
        "requirements": [{"id": key, "description": description}],
        "source": {"ref": "fixture:export", "summary": description},
    }))
    code, result = run_json_cli_result(
        "goal-acceptance", "refine", "--goal-id", f.GOAL_ID, "--agent-id", f.AGENT_ID,
        "--document", str(document), "--operation-id", key,
        "--expected-provider-revision", prior["provider_revision"], "--execute",
        registry_path=registry, runtime_root=runtime,
    )
    assert code == 0, result
    latest, todos = recovery_authority(runtime, f.GOAL_ID)
    assert latest["provider_revision"] != prior["provider_revision"]
    return latest, todos


def setup_export(tmp_path, provider, fifo):
    f = fixture_module()
    project, runtime, workspace, registry = f._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / f.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        state.read_text().replace(
            "Name the completed and next", REQUIREMENT + " Name the completed and next"
        )
    )
    summary = parse_active_state_todos(
        state.read_text(), state_path=state, item_limit=None
    )
    initialize_canonical_authority(
        runtime,
        f.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=f.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider=provider,
    )
    (workspace / "docs/input.csv").write_text(INPUT_CSV)
    (workspace / "docs/requirements.txt").write_text(REQUIREMENT)
    # The injected Host repairs this deliberate test defect before invoking it.
    (workspace / "docs/export.py").write_text(
        "import csv,io,json,time,uuid\nfrom pathlib import Path\n"
        "rows=list(csv.reader(Path('docs/input.csv').open()))\n"
        "out=io.StringIO(); writer=csv.writer(out,lineterminator='\\n')\n"
        "for row in sorted(rows): writer.writerow(row)\n"
        "body=out.getvalue(); Path('docs/export.csv').write_text(body)\n"
        f"fifo=Path({str(fifo)!r}); ack=fifo.parent / (uuid.uuid4().hex + '.ack')\n"
        "with fifo.open('w') as service: service.write(json.dumps({'body':body,'ack':str(ack)})+'\\n')\n"
        "deadline=time.monotonic()+5\nwhile not ack.exists():\n assert time.monotonic()<deadline\n time.sleep(0.01)\n"
    )
    executable = f._write_fake_codex(tmp_path)
    injected = """
import os,signal,subprocess
with pathlib.Path('host-launches.jsonl').open('a') as launches:
 launches.write(json.dumps({'pid':os.getpid(),'turn_key':re.search(r'"turn_key":"([^"]+)"',prompt).group(1)})+'\\n')
pathlib.Path('host.pid').write_text(str(os.getpid()))
pathlib.Path('received.txt').write_text(prompt)
pathlib.Path('requirements-read.txt').write_text(pathlib.Path('docs/requirements.txt').read_text())
p=pathlib.Path('docs/export.py'); p.write_text(p.read_text().replace('sorted(rows)', 'rows'))
subprocess.run([sys.executable,str(p)],check=True)
if os.environ.get('FAULT_BOUNDARY')=='tool':
 pathlib.Path(os.environ['FAULT_ROOT'],'paused').write_text('tool')
 os.kill(os.getpid(),signal.SIGSTOP)
"""
    executable.write_text(
        executable.read_text()
        .replace("#!/usr/bin/env python3", "#!" + sys.executable)
        .replace(
            'turn_key = re.search(r\'"turn_key":"([^"]+)"\', prompt).group(1)',
            injected + '\nturn_key = re.search(r\'"turn_key":"([^"]+)"\', prompt).group(1)',
        )
    )
    base = f._base_argv(
        registry=registry,
        runtime=runtime,
        workspace=workspace,
        codex_bin=executable,
        model=None,
        timeout_seconds=60,
        expected_marker=f._marker_value(1),
        turn_instance_id="synthetic-export-original",
    )
    validator = (
        "import csv,io,json,sys;from pathlib import Path;json.load(sys.stdin);assert list(csv.reader(Path('docs/export.csv').open()))==list(csv.reader(io.StringIO("
        + repr(INPUT_CSV)
        + ")))"
    )
    base[base.index("--validation-command-json") + 1] = json.dumps(
        [sys.executable, "-c", validator]
    )
    return f, runtime, workspace, registry, base


@pytest.mark.skipif(
    os.name != "posix",
    reason="SIGSTOP/SIGKILL process-fault qualification is POSIX-specific",
)
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("boundary", BOUNDARIES + NATIVE)
def test_export_interruption_preserves_requirements_and_original_settlement(
    tmp_path, export_host, provider, boundary, native_observations
):
    service_file = tmp_path / "service.py"
    service_file.write_text(SERVICE)
    downstream = tmp_path / "downstream.sqlite"
    ready = tmp_path / "service-ready"
    fifo = tmp_path / "service.fifo"
    service = subprocess.Popen(
        [sys.executable, str(service_file), str(downstream), str(fifo), str(ready)]
    )
    running = None
    try:
        wait_for(ready, service)
        f, runtime, workspace, registry, base = setup_export(
            tmp_path, provider, fifo
        )
        driver = Path(__file__).with_name("turn_interruption_driver.py")
        if boundary != "intent":
            export_host.health()
        environment = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "FAULT_ROOT": str(tmp_path),
            "FAULT_BOUNDARY": RESTORE_AT.get(boundary, boundary),
            "LOOPX_USAGE_PING": "0",
        }

        def stop_during_attempt(process: subprocess.Popen) -> None:
            _, status = os.waitpid(process.pid, os.WUNTRACED)
            assert os.WIFSTOPPED(status)
            stopped = set_goal_activation_state(
                registry_path=registry, runtime_root_override=str(runtime),
                goal_id=f.GOAL_ID, state="stopped", actor_kind="owner",
                reason="Stop a Turn during settlement", execute=True,
            )
            assert stopped["written"] and stopped["readback"]["verified"]
            if boundary in {"revoked_publish_first", "revoked_kill_publisher"}:
                prior = registry.read_bytes()
                with pytest.raises(ValueError, match="settlement is in flight"):
                    delete_stopped_goal(registry_path=registry, goal_id=f.GOAL_ID, execute=True)
                assert registry.read_bytes() == prior
            if boundary != "revoked_kill_publisher":
                process.send_signal(signal.SIGCONT)

        output = tmp_path / "first.stdout"
        errors = tmp_path / "first.stderr"
        with output.open("w") as out, errors.open("w") as err:
            running = subprocess.Popen(
                [sys.executable, str(driver), *base, "--execute"],
                cwd=ROOT,
                env=environment,
                stdout=out,
                stderr=err,
            )
            wait_for(tmp_path / "paused", running)
            if boundary in NATIVE:
                native_observations[provider, boundary] = native_handoff(
                    tmp_path, running, registry, runtime, f.GOAL_ID, boundary,
                )
                return
            journals = [
                p
                for p in (runtime / "goals" / f.GOAL_ID / "turns").glob("*.json")
                if not p.name.endswith(".lock.holder.json")
            ]
            assert len(journals) == 1
            native = environment["FAULT_BOUNDARY"] in {"spend_native_prepared", "spend_native_indexed"}
            if native:
                transaction = Path((tmp_path / "native-cut").read_text())
                prepared_receipt = json.loads(transaction.read_text())
                assert prepared_receipt["status"] == "prepared"
            before = json.loads(journals[0].read_text())
            (tmp_path / "before.json").write_text(json.dumps(before, indent=2))
            with sqlite3.connect(downstream) as database:
                (tmp_path / "downstream-before.json").write_text(
                    json.dumps(
                        database.execute(
                            "SELECT sequence,body FROM operations ORDER BY sequence"
                        ).fetchall()
                    )
                )
            plan = before["plan"]
            if boundary == "revoked_detached":
                wait_for(tmp_path / "child-ready", running)
                running.kill()
                assert running.wait(timeout=10) == -signal.SIGKILL
                cycle_authority(registry, runtime, f.GOAL_ID, recreate=True)
                (tmp_path / "release-child").touch()
                result = tmp_path / "child-result"
                wait_for(result, service)
                assert result.read_text() == "stale_goal_authority"
                observed = settlement_observations(tmp_path, runtime, workspace, f.GOAL_ID)
                assert not observed["runs"] and not observed["receipts"]
                return
            version = plan["schema_version"]
            assert version in (LOOPX_TURN_PLAN_SCHEMA_VERSION, COMPLETE_TURN_PLAN_SCHEMA_VERSION)
            source = plan if version == COMPLETE_TURN_PLAN_SCHEMA_VERSION else plan["turn_envelope"]
            capture_path = Path(source["detail_ref"]["captured_decision"]["path"])
            capture = capture_path.read_bytes()
            assert REQUIREMENT in capture.decode()
            if boundary in {"revoked_publish_first", "revoked_kill_publisher"}:
                original, = json.loads(registry.read_text())["goals"]
            if boundary == "revoked_kill_publisher":
                stop_during_attempt(running)
            if (boundary in ABA or boundary in MEMBER_REJOIN) and not boundary.endswith("_retry"):
                _, status = os.waitpid(running.pid, os.WUNTRACED)
                assert os.WIFSTOPPED(status)
                if boundary in MEMBER_REJOIN:
                    rejoin_member(registry)
                else:
                    cycle_authority(registry, runtime, f.GOAL_ID, recreate=ABA[boundary][1])
                running.send_signal(signal.SIGCONT)
                running.wait(timeout=30)
                assert running.returncode == 1
                assert json.loads(output.read_text())["error_code"] == "stale_goal_authority"
                writes = int(boundary == "revoked_peer_spend")
                assert_turn_observations(
                    settlement_observations(tmp_path, runtime, workspace, f.GOAL_ID),
                    plan, host=1, writebacks=writes, debits=0,
                    writeback_receipts=writes, debit_receipts=0,
                )
                return
            if boundary in LIVE_REVOKE:
                _, writes, spends = LIVE_REVOKE[boundary]
                stop_during_attempt(running)
                running.wait(timeout=30)
                reply = json.loads(output.read_text())
                if spends:
                    assert running.returncode == 0 and reply["status"] == "committed", reply
                else:
                    assert running.returncode == 1, reply
                    assert reply["error_code"] == "goal_stopped", json.dumps(reply)
                if boundary == "revoked_after_write_admission":
                    # The prepared journal needs readback. Verify actual zero
                    # writes and debits independently against both stores below.
                    assert reply["effects"]["state_written"] is None
                    assert reply["effects"]["quota_spent"] is None
                    journal = reply["journal_observation"]
                    assert journal["recorded_effects"]["quota_spent"] is False
                    assert journal["recovery_decision"]["resume_from"] == "durable_writeback"
                    assert journal["recovery_decision"]["reinvoke_host"] is False
                else:
                    assert reply["effects"]["state_written"] is bool(writes)
                    assert reply["effects"]["quota_spent"] is bool(spends)
                if boundary == "revoked_publish_first":
                    recreate_stopped(registry, f.GOAL_ID, original)
                assert_export(workspace, downstream, 1)
                assert_turn_observations(
                    settlement_observations(tmp_path, runtime, workspace, f.GOAL_ID),
                    plan, host=1, writebacks=writes, debits=spends,
                    writeback_receipts=writes, debit_receipts=spends,
                )
                return
            running.kill()
            running.wait(timeout=10)
            assert running.returncode == -signal.SIGKILL
        def observe():
            return settlement_observations(tmp_path, runtime, workspace, f.GOAL_ID)

        # An indexed native crash has no Python provider return. Verify the
        # actual row and receipt independently even when this call is absent.
        returned = boundary != "spend_native_indexed"
        at_cut = observe()
        step = "spend" if boundary.startswith("spend") else "writeback"
        writebacks, debits, wb_receipts, debit_receipts = CUTS[environment["FAULT_BOUNDARY"]]
        assert_turn_observations(at_cut, plan, host=int(boundary != "intent"),
            writebacks=writebacks, debits=debits, writeback_receipts=wb_receipts, debit_receipts=debit_receipts,
            instrumented=returned)
        if boundary in RETIRED:
            current = json.loads(registry.read_text())
            current["goals"][0]["status"] = "retired"
            registry.write_text(json.dumps(current))
        # Let the surviving real supervisor observe EOF and drain the stopped Host.
        resume_base = list(base)
        instance_option = resume_base.index("--turn-instance-id")
        del resume_base[instance_option : instance_option + 2]
        resume = [
            *resume_base,
            "--resume-turn-key",
            before["turn_key"],
            "--retry-failed-turn",
            "--execute",
        ]
        clean_env = {k: v for k, v in environment.items() if k != "FAULT_BOUNDARY"}
        if boundary == "spend_native_repair":
            # Die again while recovering the prepared debit, this time after
            # the index append and before the native receipt can be promoted.
            for marker in ("native-cut", "paused"):
                (tmp_path / marker).unlink()
            running = subprocess.Popen(
                [sys.executable, str(driver), *resume], cwd=ROOT,
                env={**clean_env, "FAULT_BOUNDARY": "spend_native_indexed"},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            wait_for(tmp_path / "paused", running)
            running.kill()
            assert running.wait(timeout=10) == -signal.SIGKILL
            assert Path((tmp_path / "native-cut").read_text()) == transaction
            assert json.loads(transaction.read_text()) == prepared_receipt
            returned = False
            assert_turn_observations(observe(), plan, host=1, writebacks=1, debits=1,
                writeback_receipts=1, debit_receipts=0, instrumented=False)
        if boundary in ABA or boundary in MEMBER_REJOIN or boundary in {"revoked_missing_generation", "revoked_kill_publisher"}:
            if boundary == "revoked_kill_publisher":
                recreate_stopped(registry, f.GOAL_ID, original)
            elif boundary in MEMBER_REJOIN:
                rejoin_member(registry)
            elif boundary == "revoked_missing_generation":
                before.pop("goal_authority_generation")
                journals[0].write_text(json.dumps(before))
            else:
                cycle_authority(registry, runtime, f.GOAL_ID, recreate=ABA[boundary][1])
            replay = subprocess.run(
                [sys.executable, str(driver), *resume], cwd=ROOT, env=clean_env,
                capture_output=True, text=True, timeout=60,
            )
            assert replay.returncode == 1, replay.stderr
            assert json.loads(replay.stdout)["error_code"] == "stale_goal_authority"
            assert json.loads(journals[0].read_text()) == before
            assert observe() == at_cut
            assert_export(workspace, downstream, 1)
            return
        if boundary == "revoked_retry":
            # The old process left a prepared record but no provider row.
            # Revoke after restart's Host check, before reissuing the effect.
            (tmp_path / "paused").unlink()
            running = subprocess.Popen(
                [sys.executable, str(driver), *resume], cwd=ROOT,
                env={**clean_env, "FAULT_BOUNDARY": "before_prepare"},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            wait_for(tmp_path / "paused", running)
            stop_during_attempt(running)
            stdout, stderr = running.communicate(timeout=30)
            assert running.returncode == 1, stderr
            assert json.loads(stdout)["error_code"] == "goal_stopped"
            assert observe() == at_cut
            assert_export(workspace, downstream, 1)
            return
        if boundary == "writeback":
            # A different Host cannot take over the original Turn, even after
            # the writeback provider has committed and its checkpoint was lost.
            other_host = list(resume)
            other_host[other_host.index("--host") + 1] = "generic-cli"
            journal_bytes = journals[0].read_bytes()
            refused = subprocess.run(
                [sys.executable, str(driver), *other_host],
                cwd=ROOT,
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            refusal = json.loads(refused.stdout)
            assert refused.returncode == 1, refusal
            assert "--host must match the journaled LoopX Turn plan" in refusal["error"]
            assert journals[0].read_bytes() == journal_bytes
            assert not spend_records(runtime, f.GOAL_ID)
        held = None
        if boundary.endswith("_receipt_only") or "_wrong_" in boundary:
            with partial_business_record(runtime, f.GOAL_ID, step, boundary):
                partial = observe()
                refusal = subprocess.run([sys.executable, str(driver), *resume], cwd=ROOT,
                    env=clean_env, capture_output=True, text=True, timeout=60)
                held = json.loads(refusal.stdout)
                (tmp_path / "partial-observation.json").write_text(json.dumps({
                    "boundary": boundary, "provider": provider, "before_resume": partial, "after_resume": observe(),
                    "exit_code": refusal.returncode, "response": held,
                }))
                assert refusal.returncode != 0, held
                assert held["settlement_result"]["failure"]["kind"] == "effect_outcome_unknown", held
                assert observe() == partial

        if boundary == RECOVERY_CHAIN:
            assert "durable_writeback" not in before["completed_phases"]
            assert before["status"] != "committed"
            from tests.control_plane.turn_interruption_oracle import recovery_cut, check_recovery_trace

            prior, todos = recovery_authority(runtime, f.GOAL_ID)
            assert any(item["todo_id"] == f.TODO_ID for item in todos)
            revisions = [prior["provider_revision"]]
            trace = [recovery_cut(at_cut, before, prior, revisions)]
            latest, current_todos = refine_during_recovery(
                tmp_path, runtime, registry, f, prior, "headers", "Document all column names")
            assert current_todos == todos
            revisions.append(latest["provider_revision"])

            def read_recovery(*, committed, debit_receipts):
                journal = json.loads(journals[0].read_text())
                assert journal["turn_key"] == before["turn_key"]
                assert journal["plan"] == plan
                assert (journal["status"] == "committed") == committed
                current, current_todos = recovery_authority(runtime, f.GOAL_ID)
                assert current == latest and current_todos == todos
                observed = observe()
                assert_turn_observations(observed, plan, host=1, writebacks=1, debits=1,
                    writeback_receipts=1, debit_receipts=debit_receipts)
                return journal, current, observed

            for cut in ("spend_run_only", "spend", "receipt"):
                (tmp_path / "paused").unlink()
                with errors.open("w") as err, output.open("w") as out:
                    running = subprocess.Popen(
                        [sys.executable, str(driver), *resume], cwd=ROOT,
                        env={**clean_env, "FAULT_BOUNDARY": cut}, stdout=out, stderr=err,
                    )
                    wait_for(tmp_path / "paused", running)
                    assert (tmp_path / "paused").read_text() == cut
                    running.kill()
                    assert running.wait(timeout=10) == -signal.SIGKILL
                journal, current, observed = read_recovery(
                    committed=cut == "receipt", debit_receipts=int(cut != "spend_run_only"))
                trace.append(recovery_cut(observed, journal, current, revisions))
                if cut == "spend_run_only":
                    latest, current_todos = refine_during_recovery(
                        tmp_path, runtime, registry, f, current, "encoding", "Document the export encoding")
                    assert latest["provider_revision"] not in revisions and current_todos == todos
                    revisions.append(latest["provider_revision"])
                assert "durable_writeback" in journal["completed_phases"]
                assert ("quota_spend" in journal["completed_phases"]) == (cut == "receipt")

        def recover() -> subprocess.CompletedProcess[str]:
            reply = subprocess.run([sys.executable, str(driver), *resume], cwd=ROOT,
                env=clean_env, capture_output=True, text=True, timeout=60)
            if boundary == RECOVERY_CHAIN:
                # A second replay must not hide a regression during the first.
                read_recovery(committed=True, debit_receipts=1)
            return reply

        if native or boundary in {"writeback_before_effect", "spend_before_effect", "spend_run_only"}:
            # Two fresh CLI processes race to recover the same journal. The
            # downstream service records every call, including duplicates.
            with ThreadPoolExecutor(max_workers=2) as pool:
                left, right = pool.submit(recover), pool.submit(recover)
                results = [left.result(), right.result()]
            winners = []
            for result in results:
                reply = json.loads(result.stdout)
                if result.returncode == 1:
                    assert reply["reason"] == "turn_lane_in_flight", reply
                    assert reply["resume_turn_key"] == before["turn_key"]
                    assert not any(reply["effects"].values())
                    continue
                assert result.returncode == 0 and reply["status"] == "committed", reply
                if reply["replayed"]:
                    assert not any(reply["effects"].values())
                else:
                    winners.append(result)
                assert reply["receipt"]["turn_key"] == before["turn_key"]
                assert not reply["effects"]["host_invoked"]
            restarted, = winners
        else:
            restarted = recover()
        payload = json.loads(restarted.stdout)
        if boundary in {"intent", "tool"}:
            assert restarted.returncode == 1, payload
            assert "recovery_decision" in payload, payload
            assert payload["recovery_decision"]["reason"] == "host_outcome_unknown", (
                payload
            )
            assert payload["recovery_decision"]["reinvoke_host"] is False
            assert len(spend_records(runtime, f.GOAL_ID)) == 0
            assert json.loads(journals[0].read_text()) == before
        elif boundary in RETIRED:
            assert restarted.returncode == 1, payload
            assert payload.get("ok") is False, payload
            assert "goal_not_registered" in json.dumps(payload), payload
            # Retirement has no terminal replay exception. Preserve the original
            # receipt/debit while refusing every new recovery invocation.
            assert observe() == at_cut
            assert json.loads(journals[0].read_text()) == before
        else:
            assert restarted.returncode == 0 and payload["status"] == "committed", (
                payload
            )
            rows = spend_records(runtime, f.GOAL_ID)
            assert len(rows) == 1, rows
            if boundary == "writeback":
                assert payload["effects"]["host_invoked"] is False
                assert payload["receipt"]["turn_key"] == before["turn_key"]
                effect_id = plan["transaction"]["settlement_plan"]["identity"]["effect_id"]
                assert rows[0]["effect_ref"] == f"{effect_id}#quota_spend"
            if native:
                assert rows[0]["quota_spend_commit"]["request_digest"] == prepared_receipt["request_digest"]
                if boundary == "spend_native_prepared":
                    assert json.loads(transaction.read_text())["status"] == "committed"
            repeated = recover()
            assert repeated.returncode == 0, repeated.stdout + repeated.stderr
            assert not any(json.loads(repeated.stdout)["effects"].values())
            assert len(spend_records(runtime, f.GOAL_ID)) == 1
        if boundary == RECOVERY_CHAIN:
            check_recovery_trace(trace)
            assert payload["replayed"] and not any(payload["effects"].values())
            assert all(row["status"] == "receipt_repaired" for row in observe()["receipts"])
        final_observation = observe()
        if boundary not in RETIRED:
            settled = int(boundary not in {"intent", "tool"})
            assert_turn_observations(final_observation, plan, host=int(boundary != "intent"),
                writebacks=settled, debits=settled, writeback_receipts=settled, debit_receipts=settled,
                instrumented=returned)
        if boundary.endswith("_run_only") or boundary in {"spend_native_indexed", "spend_native_repair"}:
            event_kind = "refresh_state" if step == "writeback" else "quota_spend"
            repaired, = [r for r in final_observation["receipts"] if r["event_kind"] == event_kind]
            assert repaired["status"] == "receipt_repaired"
        if native:
            from loopx.control_plane.quota.spend_commit import replay_quota_spend_by_effect_ref
            marker = transaction.read_bytes()
            check = replay_quota_spend_by_effect_ref(
                runtime, goal_id=f.GOAL_ID, effect_ref=prepared_receipt["effect_id"],
                agent_id=rows[0]["agent_id"], read_only=True, registry_path=registry,
                goal_ref=plan.get("goal_ref"), spend_request={"slots": 1, "source": "adapter"},
            )
            assert check["ok"] and check["replay_found"] and not check["appended"], check
            assert transaction.read_bytes() == marker and observe() == final_observation
        assert_host_stopped(workspace)
        assert capture_path.read_bytes() == capture
        assert_export(workspace, downstream, 0 if boundary == "intent" else 1)
        with sqlite3.connect(downstream) as database:
            downstream_rows = database.execute(
                "SELECT sequence,body FROM operations ORDER BY sequence"
            ).fetchall()
        evidence = os.environ.get(
            "LOOPX_RECOVERY_EVIDENCE_DIR", str(tmp_path / "evidence")
        )
        if evidence:
            target = Path(evidence)
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{provider}-{boundary}.json").write_text(
                json.dumps(
                    {
                        "synthetic": True,
                        "provider": provider,
                        "boundary": boundary,
                        "signal": "SIGKILL",
                        "before": before,
                        "at_cut": at_cut,
                        "receipt_only_hold": held,
                        "final_observation": final_observation,
                        "recovery": payload,
                        "downstream_calls": len(downstream_rows),
                        "downstream_records": downstream_rows,
                        "artifact": (workspace / "docs/export.csv").read_text()
                        if downstream_rows
                        else None,
                        "capture_sha256": hashlib.sha256(capture).hexdigest(),
                        "python": platform.python_version(),
                        "sqlite": sqlite3.sqlite_version,
                        "stop_observation": "host_not_started"
                        if boundary == "intent"
                        else "host_stopped",
                        "settlement_records": spend_records(runtime, f.GOAL_ID),
                        "settlements": len(spend_records(runtime, f.GOAL_ID)),
                        "stderr": restarted.stderr,
                    },
                    indent=2,
                )
            )
    finally:
        if running is not None and running.poll() is None:
            running.kill()
            running.wait(timeout=10)
        service.terminate()
        service.wait(timeout=10)


@pytest.mark.skipif(
    os.name != "posix", reason="the independent service uses a POSIX FIFO"
)
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("cycle", [None, "resume", "recreate"])
def test_normal_export_control_uses_the_same_requirements_and_result(
    tmp_path, export_host, provider, cycle
):
    service_file = tmp_path / "service.py"
    service_file.write_text(SERVICE)
    downstream, fifo, ready = (
        tmp_path / name for name in ("downstream.sqlite", "service.fifo", "ready")
    )
    service = subprocess.Popen(
        [sys.executable, str(service_file), str(downstream), str(fifo), str(ready)]
    )
    try:
        wait_for(ready, service)
        f, runtime, workspace, _registry, base = setup_export(
            tmp_path, provider, fifo
        )
        if cycle:
            cycle_authority(_registry, runtime, f.GOAL_ID, recreate=cycle == "recreate")
        export_host.health()
        normal = subprocess.run(
            [str(Path(sys.executable).with_name("loopx")), *base, "--execute"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
        payload = json.loads(normal.stdout)
        assert normal.returncode == 0 and payload["status"] == "committed", payload
        assert len(spend_records(runtime, f.GOAL_ID)) == 1
        journal, = [p for p in (runtime / "goals" / f.GOAL_ID / "turns").glob("*.json")
                    if not p.name.endswith(".lock.holder.json")]
        final_observation = settlement_observations(tmp_path, runtime, workspace, f.GOAL_ID)
        assert_turn_observations(final_observation, json.loads(journal.read_text())["plan"], host=1,
                                 writebacks=1, debits=1, writeback_receipts=1, debit_receipts=1,
                                 instrumented=False)
        assert_export(workspace, downstream, 1)
        assert_host_stopped(workspace)
        with sqlite3.connect(downstream) as database:
            operations = database.execute(
                "SELECT sequence,body FROM operations ORDER BY sequence"
            ).fetchall()
        evidence = tmp_path / "evidence"
        evidence.mkdir()
        (evidence / f"{provider}-normal.json").write_text(
            json.dumps(
                {
                    "synthetic": True,
                    "provider": provider,
                    "boundary": "normal",
                    "signal": None,
                    "final_observation": final_observation,
                    "recovery": payload,
                    "downstream_calls": len(operations),
                    "downstream_records": operations,
                    "artifact": (workspace / "docs/export.csv").read_text(),
                    "settlements": len(spend_records(runtime, f.GOAL_ID)),
                },
                indent=2,
            )
        )
    finally:
        service.terminate()
        service.wait(timeout=10)
