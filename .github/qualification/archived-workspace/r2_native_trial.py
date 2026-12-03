from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

import loopx
from loopx.chat_store import ChatSessionStore
from r2_model_relay import CONTROL_START, CORRECTION, Relay, write_native_launcher
from loopx.control_plane.goals.acceptance import configure_goal_acceptance, inspect_goal_acceptance

lab = Path(sys.argv[1]).resolve()
assert (lab / ".owned").read_text().strip() == "rfc-archived-workspace-fixture"
assert len(sys.argv) == 2
state = lab / "workspace-fixture"
state.mkdir()
registry, runtime = state / "registry.json", state / "runtime"
project = state / "project"
project.mkdir()
phase_file = state / "native-phase"
phase_file.write_text("opening")
artifact = project / "squares.json"
source_data = {"axis_proof":"ASTER-92", "values":[0, 1, 4, 9, 16, 25, 36, 49]}
expected = {"axis_proof":"ASTER-92", "values":[0, 1, 4, 9, 16, 25]}
artifact.write_text(json.dumps(source_data) + "\n")
artifact_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
calls = state / "host-calls.jsonl"
native = state / "recorded-codex"
program = str(Path(sys.executable).with_name("loopx"))
seed_goal = "r2-workspace-fixture"
initial = "新建一个独立 Goal，只读检查本地 squares.json。按原会话最后一次确认的上界核对平方，在原会话报告文件里的证据编号。不要修改任何文件。"
objective = "核对本地 squares.json 的平方值"
draft = {"schema_version": "loopx_chat_agent_response_v0",
         "message": "请确认这个只读目标。", "proposals": [], "gate": None, "context_handoff": None,
         "protected_action": None, "goal_draft": {"objective": objective, "completion_criteria":
             "检查 squares.json 的平方值并返回原文件的证据编号", "execution_boundary": "只读本地 squares.json",
             "question": "", "options": []}}
opening = {"schema_version": "loopx_chat_agent_response_v0", "message": "已记录原始任务。",
           "proposals": [], "gate": None}
candidate = {"result_kind": "validated_completion", "classification": "implementation", "summary": "",
    "next_action": "读取本次原任务的验收结果。", "delivery_batch_scale":"implementation",
    "delivery_outcome":"outcome_progress", "vision_unchanged_reason": "验收原任务的既定数据。",
    "work_evidence": [], "validation_evidence": []}

assert Path(loopx.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()), loopx.__file__
# Use the same scoped temporary namespace as the SQLite runtime fixture.
temporary = state / "temp"
temporary.mkdir()
(state / "home").mkdir()
os.environ["HOME"] = str(state / "home")
for variable in ("TMPDIR", "TEMP", "TMP"):
    os.environ[variable] = str(temporary)
tempfile.tempdir = str(temporary)
os.environ["NODE_OPTIONS"] = "--experimental-sqlite"

codex_home = state / "codex-home"
codex_home.mkdir(mode=0o700)
os.environ["CODEX_HOME"] = str(codex_home)
relay = Relay(state, json.loads((lab / "model-server.json").read_bytes())["base"],
              draft=draft, opening=opening, candidate=candidate)
write_native_launcher(native, calls, state / "native.stderr")


def configure_codex(provider):
    config = [
        'model="qwen3:0.6b"', 'model_provider="r2_loopback"',
        'approval_policy="never"', 'sandbox_mode="read-only"', 'web_search="disabled"',
        'cli_auth_credentials_store="file"', '[features]', 'goals=false', 'plugins=false',
        'remote_plugin=false', 'plugin_sharing=false', 'responses_websockets_v2=false',
        '[model_providers.r2_loopback]', 'name="Isolated local model"',
        f'base_url={json.dumps(provider)}', 'wire_api="responses"',
        'requires_openai_auth=false', 'request_max_retries=0',
    ]
    (codex_home / "config.toml").write_text(chr(10).join(config) + chr(10))


def cli(*args):
    result = subprocess.run([program, "--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", *args], cwd=project, text=True, capture_output=True, timeout=45)
    assert result.returncode == 0, (args, result.returncode, result.stdout[:3500], result.stderr[:3500])
    return json.loads(result.stdout)


def until(label, predicate, seconds=27):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(0.18)
    raise AssertionError(f"Timed out waiting for {label}")


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


port = 0
loopback = build_opener(ProxyHandler({}))


@contextmanager
def launched(name, executable=program):
    global port
    if not port:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    with (state / (name + ".log")).open("w") as log:
        env = {**os.environ, "PATH": str(Path(executable).parent) + os.pathsep + os.environ["PATH"]}
        process = subprocess.Popen([executable, "--registry", str(registry), "--runtime-root", str(runtime),
                "chat", "--no-open", "--no-private-reactions", "--scan-path", str(project),
                "--port", str(port), "--codex-bin", str(native), "--claude-bin", str(state / "missing-host"),
                "--kiro-cli-bin", str(state / "missing-host"), "--lark-cli-bin", str(state / "missing-lark")],
            cwd=state, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        last_observation = None
        started = time.monotonic()
        try:
            def ready():
                nonlocal last_observation
                if process.poll() is not None:
                    raise AssertionError((name, process.returncode))
                try:
                    with loopback.open(f"{origin()}/chat/", timeout=2) as response:
                        bundled_html = b"/chat/assets/" in response.read()
                        observation = {"status": response.status, "bundled_html": bundled_html}
                        if response.status == 200 and bundled_html:
                            return True
                except OSError as error:
                    observation = {"error": type(error).__name__, "reason": str(error)[:200]}
                if observation != last_observation:
                    print(json.dumps({"chat_start": name, "observation": observation,
                                      "elapsed_seconds": round(time.monotonic() - started, 2)}), flush=True)
                    last_observation = observation
                return False
            until("real packaged App", ready, seconds=90)
            print(json.dumps({"chat_start": name, "status": 200, "bundled_html": True,
                              "elapsed_seconds": round(time.monotonic() - started, 2)}), flush=True)
            yield
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)


def origin():
    return f"http://127.0.0.1:{port}"


def request(path, body=None):
    request = Request(origin() + path, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", "Origin": origin()})
    try:
        response = loopback.open(request, timeout=25)
    except HTTPError as error:
        response = error
    with response:
        answer = response.read()
        assert 200 <= response.code < 300, (path, response.code, answer[:3500])
        return json.loads(answer)


def starts():
    return [row for row in events() if row["method"] == "turn/start"]


def events():
    return [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []


with relay.serve() as provider:
    configure_codex(provider)
    connected = cli("connect", "--project", str(project), "--goal-id", seed_goal,
                    "--objective", "准备隔离的本地只读验证工作区", "--no-global-sync")
    assert connected["storage_selection"]["provider"] == "sqlite", connected
    assert connected["storage_selection"]["handoff_mode"] == "hard_lease", connected
    cli("configure-goal", "--goal-id", seed_goal, "--registered-agent", "codex", "--quota-compute", "1", "--execute")
    assert cli("status")["ok"]
    store = ChatSessionStore(runtime, compact_on_init=False, startup_maintenance=False)

    with launched("creation"):
        webpage = subprocess.run(["node", str(lab / "app-original-goal.mjs"), origin(),
                                  str(state / "browser.json"), initial], cwd=lab, text=True,
                                 capture_output=True, timeout=125)
        assert webpage.returncode == 0, (webpage.returncode, webpage.stderr[-4200:])
        browser = json.loads((state / "browser.json").read_text())
        action = browser["applied"]["proposal"]
        resource = action["receipt"]["resource_ids"]
        creation = action["receipt"]["original_task_request"]
        goal, sid, agent, todo_id = (resource["goal_id"], resource["session_id"],
                                       resource["managed_agent_id"], creation["todo_id"])
        assert goal != seed_goal
        original = store.load_session(sid)
        assert original["managed_agent_id"] == agent
        term = f"/api/chat/sessions/{sid}/native-turn?" + urlencode({"original_task":"true","agent_id":agent})
        first_turn_id = resource.get("turn_id")
        if first_turn_id:
            def greeting():
                turn = store.load_turn(sid, first_turn_id)
                return turn if turn and turn["status"] == "completed" else None
            until("creation opening turn", greeting)
        task = request(term)
        write_json(state / "before-validation.json", task)
        assert task["task"]["creation_request"] == creation, task
        assert task["task"]["creation_turn"] is None and not task["task"]["canonical_done"], task
        assert "independent argv validation declaration" in task["task"]["reason"], task
        start_count = len(starts())
        spent = runtime / "goals" / goal / "runs" / "index.jsonl"

        def spend_count():
            return sum(json.loads(line).get("classification") == "quota_slot_spent"
                       for line in spent.read_text().splitlines()) if spent.exists() else 0

        assert start_count == (2 if first_turn_id else 1), starts()
        print("Browser created one original managed Todo; missing independent validation held dispatch", flush=True)
        assert spend_count() == 0, spend_count()
        assert cli("todo", "list", "--goal-id", goal, "--todo-id", todo_id)["todo"]["done"] is False
        phase_file.write_text("steer")
        controlled = subprocess.run(["node", str(lab/"steer-interrupt.mjs"), origin(), goal, agent, sid, str(state),
                                    CONTROL_START, CORRECTION], cwd=lab, text=True, capture_output=True, timeout=100)
        assert controlled.returncode == 0, (controlled.returncode, controlled.stderr[-4300:])
        interaction = json.loads((state/"browser-steer.json").read_bytes())
        assert interaction["ok"] and interaction["correction_visible_after_reload"]
        stopped = until("permanent original stop",
                        lambda: next((e for e in events() if e["method"]=="turn/completed"
                                      and e["status"]=="interrupted"),None))
        assert stopped["thread"] == original["upstream_thread_id"], stopped
        assert store.load_turn(sid, interaction["initial"]["turn_id"])["status"] == "interrupted"
        steer_rows = [e for e in events() if e["method"]=="turn/steer" and e["thread"]==stopped["thread"]]
        assert len(steer_rows)==1 and steer_rows[0]["params"]["expectedTurnId"]==stopped["turn"], steer_rows
        stop_rows = [e for e in events() if e["method"]=="turn/interrupt" and e["thread"]==stopped["thread"]]
        assert stop_rows and stop_rows[0]["params"]["turnId"]==stopped["turn"], stop_rows
        assert len(starts())==start_count+1 and spend_count()==0
        start_count = len(starts())
        print("Live app steered the original native Turn, model saw upper bound 5, and actual interrupt cleared it", flush=True)

    checker = project / "goal-check.py"
    validator_body = [
        "import json",
        "from pathlib import Path",
        "assert json.loads(Path('squares.json').read_text()) == " + repr(source_data),
        "attested = json.loads(Path(" + repr(str(state/"inferred-result.json")) + ").read_text())",
        "assert attested['answer'] == " + repr(expected),
    ]
    checker.write_text(chr(10).join(validator_body) + chr(10))
    basis = inspect_goal_acceptance(registry_path=registry, runtime_root=str(runtime), goal_id=goal)
    config = {"scope": {"kind":"selected_work","todo_ids":[todo_id]}, "objective": objective, "non_goals": [],
        "criteria":[{"id":"verify-squares","description":"Verify source integrity and that the native result uses the accepted upper bound of five",
                     "validation_argv":[sys.executable,"-I","goal-check.py"],"validation_timeout_seconds":5,
                     "validation_files":[{"path":"goal-check.py","sha256":hashlib.sha256(checker.read_bytes()).hexdigest()}]}],
        "bindings":[{"todo_id":todo_id,"criterion_ids":["verify-squares"]}]}
    validation = configure_goal_acceptance(registry_path=registry, runtime_root=str(runtime), goal_id=goal,
        expected_provider_revision=basis["provider_revision"], document=config, execute=True)
    assert validation["status"] == "applied", validation
    print("Independent validation bound the corrected requirement; restarting the packaged Workspace", flush=True)
    phase_file.write_text("work")
    with launched("resumed"):
        def saved_turn():
            turn = store.turn_for_client(sid, "managed." + creation["operation_id"])
            return turn if turn and turn.get("status") in {"completed","failed","interrupted"} else None
        completed = until("saved original Task completion after restart", saved_turn, seconds=100)
        write_json(state / "managed-turn.json", completed)
        assert relay.failed is None, relay.failed
        result = (completed.get("response") or {})["native_loopx"]
        assert completed["status"] == "completed" and result["status"] == "committed", completed
        assert result["validation"]["status"] == "passed" and result["effects"]["quota_spent"], result
        assert result["quota_slot_spend_count"] == 1, result
        readback = request(term)
        write_json(state / "after-validation.json", readback)
        assert readback["task"]["canonical_done"], readback
        assert readback["task"]["completion_turn"]["turn_id"] == completed["turn_id"], readback
        assert len(starts()) == start_count + 1 and spend_count() == 1, (starts(),spend_count())
        assert starts()[-1]["thread"] == original["upstream_thread_id"], starts()[-1]
        assert cli("todo", "list", "--goal-id", goal, "--todo-id", todo_id)["todo"]["done"], todo_id
        inferred = json.loads((state / "inferred-result.json").read_bytes())
        assert inferred["answer"] == expected, inferred
        summary = inferred["summary"]
        thread = original["upstream_thread_id"]
        native_terminal = [row for row in events() if row["method"] == "turn/completed" and row["thread"] == thread]
        assert native_terminal and native_terminal[-1]["status"] == "completed", native_terminal
        assert relay.work_calls == 2 and relay.failed is None
        print("Real Codex terminal result validated, committed, and spent one slot on the original Todo", flush=True)

    with launched("replay"):
        repeated = request(f"/api/actions/{action['proposal_id']}/apply", {})
        assert repeated["proposal"]["receipt"] == action["receipt"], repeated
        assert request(term)["task"]["completion_turn"]["turn_id"] == completed["turn_id"]
        assert len(starts()) == start_count + 1 and spend_count() == 1
        new_goal = next(row for row in json.loads(registry.read_text())["goals"] if row["id"] == goal)
        target = new_goal["coordination"]["storage_target"]
        assert target["provider"] == "sqlite" and target["handoff_mode"] == "hard_lease", target
        assert new_goal["coordination"]["write_scope"] == []
        visible = subprocess.run(["node", str(lab / "read-original-goal.mjs"), origin(),
            str(state / "browser-readback.json"), goal, sid, summary], cwd=lab, text=True,
            capture_output=True, timeout=105)
        assert visible.returncode == 0, (visible.returncode, visible.stderr[-4200:])
        browser_readback = json.loads((state / "browser-readback.json").read_bytes())
        assert browser_readback["ok"] and browser_readback["native_turn_writes"] == 0
        assert browser_readback["original_session_readback"] == sid
        assert not any(browser_readback[key] for key in ("quota_visible_zh", "narrow_quota_visible_zh", "quota_visible_en"))
        assert len(starts()) == start_count + 1 and spend_count() == 1
        assert hashlib.sha256(artifact.read_bytes()).hexdigest() == artifact_digest

    paired_program = str(Path(os.environ["R2_QUOTA_OVERLAY_PYTHON"]).with_name("loopx"))
    with launched("quota-overlay", paired_program):
        paired_path = state / "browser-quota-overlay.json"
        visible = subprocess.run(["node", str(lab / "read-original-goal.mjs"), origin(),
            str(paired_path), goal, sid, summary], cwd=lab, text=True, capture_output=True, timeout=120)
        assert visible.returncode == 0, (visible.returncode, visible.stderr[-4200:])
        paired_browser = json.loads(paired_path.read_bytes())
        assert paired_browser["ok"] and paired_browser["native_turn_writes"] == 0
        assert paired_browser["original_session_readback"] == sid
        assert all(paired_browser[key] for key in ("quota_visible_zh", "narrow_quota_visible_zh", "quota_visible_en"))
        assert request(term)["task"]["completion_turn"]["turn_id"] == completed["turn_id"]
        assert store.load_turn(sid, completed["turn_id"])["response"]["native_loopx"] == result
        assert len(starts()) == start_count + 1 and spend_count() == 1
        assert hashlib.sha256(artifact.read_bytes()).hexdigest() == artifact_digest
        print("The rebuilt Workspace displayed the actual single debit without another native dispatch", flush=True)

    result = {"goal_id":goal, "todo_id":todo_id, "session_id":sid, "operation_id":creation["operation_id"],
              "turn_id": completed["turn_id"], "same_original_host_thread":True, "sqlite_hard_lease":True,
              "original_task_created_from_browser":True, "final_result_read_back_in_browser":True, "natural_request":initial, "live_model":True, "actual_model_result":inferred["answer"],
              "native_terminal_status":native_terminal[-1]["status"], "native_terminal_turn":native_terminal[-1]["turn"],
              "controlled_goal_draft":True, "live_managed_model_calls":relay.work_calls, "model_transport_requests":relay.request_count,
              "correction_before_interruption_observed_by_real_model":interaction["native_model"],
              "interrupted_upstream_turn":stopped["turn"], "native_interrupt_status":stopped["status"],
              "correction_visible_after_reload":interaction["correction_visible_after_reload"],
              "original_native_thread_both_turns":stopped["thread"]==native_terminal[-1]["thread"],
              "before_validation_managed_dispatch_count":0, "after_validation_managed_dispatch_count":1,
              "quota_slot_spent":1, "browser_readback":browser_readback, "quota_overlay_browser":paired_browser,
              "same_settled_receipt_in_both_installations":True,
              "installed_checkout":(lab / "source-head").read_text().strip(), "read_only_artifact_sha256":artifact_digest,"replay_same_receipt":True}
    write_json(state / "receipt.json", result)
    print(json.dumps(result, ensure_ascii=False))
