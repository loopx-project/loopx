"""End-to-end Phase 2 tests for OAR-backed DSH, ACP, Codex, and doctor surfaces."""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path

import pytest

from loopx.chat import acp as chat_acp
from loopx.chat import dsh as chat_dsh
from loopx.chat.agent import CodexChatAgentError
from loopx.control_plane.turn_driver import host_failure
from loopx.doctor import render_doctor_markdown
from loopx.hosts.dsh import turn_host_adapter
from loopx.hosts.dsh.host_failure_map import classify_dsh_failure
from loopx.hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    collect_oar_runtime_readiness,
)


def _scripted_client(tmp_path: Path) -> OarSessionClient:
    return OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )


def test_dsh_chat_adapter_streams_reuses_session_and_supports_native_abort(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"chunks": ["Hel", "lo ", "DSH!"]},
                {"text": "Second turn on same session."},
                {"delayMs": 5_000, "text": "Should be aborted."},
            ],
        }
    )
    adapter = chat_dsh.DshChatAdapter(
        work_dir=tmp_path,
        session_id=str(opened["native_session_id"]),
        objective="Steward DSH E2E",
        provider="deepseek-official",
        model="deepseek-reasoner",
        reasoning_effort="high",
        oar_client=client,
    )
    adapter._oar_session_key = str(opened["session_key"])
    assert adapter.capabilities()["streaming"] is True
    assert adapter.capabilities()["interrupt"] is True

    events_1: list[tuple[str, dict[str, object]]] = []
    events_2: list[tuple[str, dict[str, object]]] = []
    try:
        answer_1 = adapter.start_turn(
            "Greet me.",
            lambda kind, payload: events_1.append((kind, payload)),
        )
        assert answer_1["message"] == "Hello DSH!"
        assert any(kind == "answer.delta" for kind, _ in events_1)
        assert any(
            kind == "answer.final"
            and isinstance(payload.get("response"), dict)
            and payload["response"].get("message") == "Hello DSH!"
            for kind, payload in events_1
        )

        answer_2 = adapter.start_turn(
            "Follow up.",
            lambda kind, payload: events_2.append((kind, payload)),
        )
        assert answer_2["message"] == "Second turn on same session."
        assert adapter._oar_session_key == str(opened["session_key"])

        abort_errors: list[BaseException] = []
        abort_events: list[tuple[str, dict[str, object]]] = []

        def run_third() -> None:
            try:
                adapter.start_turn(
                    "Long running turn.",
                    lambda kind, payload: abort_events.append((kind, payload)),
                )
            except BaseException as exc:  # pragma: no cover - captured for assertion
                abort_errors.append(exc)

        worker = threading.Thread(target=run_third)
        worker.start()
        time.sleep(0.15)
        adapter.interrupt_turn()
        worker.join(timeout=10.0)
        assert not worker.is_alive()
        if abort_errors:
            assert isinstance(abort_errors[0], CodexChatAgentError)
    finally:
        adapter.close_session()
        sessions = client.list_sessions()
        assert sessions["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (("kimi", "acp"), "kimi"),
        (("/usr/local/bin/opencode", "acp"), "opencode"),
        (("agy", "acp"), "antigravity"),
        (("antigravity", "acp"), "antigravity"),
        (("qwen", "--acp"), "qwen"),
        (("devin", "acp"), "devin"),
        (("codebuddy", "acp"), "codebuddy"),
        (("qoder", "acp"), "qoder"),
        (("factory", "acp"), "factory"),
        (("droid", "acp"), "factory"),
        (("kiro-cli", "acp"), None),
        (("python3", "/tmp/custom_acp.py"), None),
    ],
)
def test_acp_runtime_promotion_resolution(
    command: tuple[str, ...],
    expected: str | None,
) -> None:
    assert chat_acp.resolve_oar_acp_runtime(command) == expected


def test_acp_adapter_oar_backed_streaming_and_close(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"chunks": ["ACP ", "via ", "OAR!"]},
            ],
        }
    )
    adapter = chat_acp.ACPStdioAdapter(
        process=None,
        messages=queue.Queue(),
        session_id=str(opened["native_session_id"]),
        work_dir=tmp_path,
        agent_work_dir=tmp_path,
        agent_capabilities={"loadSession": True, "oar_runtime_id": "scripted"},
        _oar_client=client,
        _oar_session_key=str(opened["session_key"]),
        _oar_runtime_id="scripted",
    )
    events: list[tuple[str, dict[str, object]]] = []
    try:
        reply = adapter.start_turn(
            "Hello ACP",
            lambda kind, payload: events.append((kind, payload)),
        )
        assert reply["message"] == "ACP via OAR!"
        assert any(kind == "answer.delta" for kind, _ in events)
        assert any(
            kind == "answer.final"
            and isinstance(payload.get("response"), dict)
            and payload["response"].get("message") == "ACP via OAR!"
            for kind, payload in events
        )
    finally:
        adapter.close_session()
        assert client.list_sessions()["active_sessions"] == 0
        client.shutdown()
        client.close_transport()


def test_dsh_turn_host_adapter_runs_real_oar_session_end_to_end(tmp_path: Path, monkeypatch) -> None:
    client = _scripted_client(tmp_path)
    answer = json.dumps(
        {
            "result_kind": "wait",
            "classification": "oar_dsh_turn_verified",
            "summary": "DSH turn executed through OAR session host.",
        }
    )
    dsh_params = turn_host_adapter.build_oar_dsh_session_params(
        provider="deepseek-official",
        model="deepseek-reasoner",
        reasoning_effort="high",
        workspace=tmp_path,
        dsh_home=tmp_path / "dsh-home",
        max_tokens=2048,
        cordis=None,
        runtime_bin=None,
    )
    assert dsh_params["runtimeId"] == "dsh"
    assert dsh_params["permissionMode"] == "workspace_write"
    assert dsh_params["sessionLogUpload"] == "off"
    assert dsh_params["provider"] == "deepseek-official"

    orig_builder = turn_host_adapter.build_oar_dsh_session_params
    try:
        def _scripted_params(*args, **kwargs):
            built = dict(orig_builder(*args, **kwargs))
            built["runtimeId"] = "scripted"
            built.pop("sessionLogUpload", None)
            built["scriptedTurns"] = [{"text": answer}]
            return built

        turn_host_adapter.build_oar_dsh_session_params = _scripted_params  # type: ignore[assignment]
        opened_ids = []
        open_session = client.open_session

        def record_open(params):
            opened = open_session(params)
            opened_ids.append(opened["native_session_id"])
            return opened

        monkeypatch.setattr(client, "open_session", record_open)
        stored_ids = []
        outcome = turn_host_adapter.run_dsh_turn(
            prompt="Analyze state and emit JSON.",
            session_id="dsh-e2e-session",
            workspace=tmp_path,
            session_root=tmp_path / "dsh-home",
            provider="deepseek-official",
            model="deepseek-reasoner",
            reasoning_effort="high",
            max_tokens=2048,
            cordis=None,
            runtime_bin=None,
            request_timeout_seconds=30.0,
            oar_client=client,
            store_created_session=stored_ids.append,
        )
        assert stored_ids == opened_ids
        assert stored_ids[0] != "dsh-e2e-session"
        assert outcome["final_response"] == answer
        assert outcome["finish_reason"] == "stop"
        assert turn_host_adapter.terminal_error_reason(outcome) is None
    finally:
        turn_host_adapter.build_oar_dsh_session_params = orig_builder  # type: ignore[assignment]
        client.shutdown()
        client.close_transport()


@pytest.mark.parametrize("resume", [False, True])
def test_dsh_open_reports_missing_executable_before_session_restore(tmp_path: Path, resume: bool):
    client = _scripted_client(tmp_path)
    try:
        with pytest.raises(host_failure.BuiltInHostError) as caught:
            turn_host_adapter.run_dsh_turn(
                prompt="unused", session_id="fixture", workspace=tmp_path,
                session_root=tmp_path / "sessions", provider="deepseek-official",
                model="deepseek-reasoner", reasoning_effort="high", max_tokens=2048,
                cordis=None, runtime_bin=str(tmp_path / "missing-dsh"),
                request_timeout_seconds=5, resume_existing=resume, oar_client=client,
            )
        assert caught.value.reason == "oar_runtime_unavailable"
        assert caught.value.failure_kind == "contract_rejected"
    finally:
        client.shutdown()
        client.close_transport()


def test_oar_failure_mapping_surfaces_into_dsh_host_failure_map() -> None:
    auth_err = OarHostError("oar_auth", "expired token", failure_kind="auth_failed")
    assert classify_dsh_failure(auth_err) == "auth_failed"

    rate_err = OarHostError("oar_rate", "429 too many requests", failure_kind="rate_limited")
    assert classify_dsh_failure(rate_err) == "rate_limited"

    assert classify_dsh_failure(auth_err) in host_failure.HOST_FAILURE_KINDS
    assert classify_dsh_failure(rate_err) in host_failure.HOST_FAILURE_KINDS


def test_doctor_oar_runtime_readiness_and_markdown_rendering() -> None:
    readiness = collect_oar_runtime_readiness()
    assert readiness["schema_version"] == "loopx_oar_readiness_v0"
    assert readiness["ready"] is True
    assert readiness["engine_selected"] is True
    assert isinstance(readiness["oar_version"], str) and readiness["oar_version"]

    markdown = render_doctor_markdown(
        {
            "ok": True,
            "agent_type": "codex",
            "oar_runtime": readiness,
            "checks": [],
        }
    )
    assert "- oar_runtime: `ready=True`" in markdown
    assert f"version=`{readiness['oar_version']}`" in markdown


@pytest.mark.parametrize(
    ("returned_id", "resume", "reason"),
    [(None, False, "dsh_session_identity_missing"), ("different", True, "dsh_session_restore_failed")],
)
def test_bound_dsh_turn_rejects_unusable_open_before_prompt(tmp_path, returned_id, resume, reason):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    client.open_session.return_value = {"session_key": "opened", "native_session_id": returned_id}
    stored = []
    with pytest.raises(host_failure.BuiltInHostError, match=reason):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id="selected", workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort="high",
            max_tokens=2048, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=resume, store_created_session=stored.append, oar_client=client,
        )
    client.prompt_stream.assert_not_called()
    client.close_session.assert_called_once_with("opened")
    assert stored == []


def test_cancelled_resume_closes_open_handle_before_dispatch(tmp_path):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    client.open_session.return_value = {"session_key": "handle", "native_session_id": "selected"}
    before_prompt = Mock()

    def confirm_resume():
        client.open_session.assert_called_once()
        raise host_failure.BuiltInHostError("dsh_session_binding_changed", failure_kind="contract_rejected")

    with pytest.raises(host_failure.BuiltInHostError, match="dsh_session_binding_changed"):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id="selected", workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort="high",
            max_tokens=2048, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=True, confirm_resume=confirm_resume, before_prompt=before_prompt, oar_client=client,
        )
    before_prompt.assert_not_called()
    client.prompt_stream.assert_not_called()
    client.close_session.assert_called_once_with("handle")


def test_resume_without_identity_rejects_before_open(tmp_path):
    from unittest.mock import Mock

    client = Mock(spec=OarSessionClient)
    with pytest.raises(host_failure.BuiltInHostError, match="dsh_session_binding_missing"):
        turn_host_adapter.run_dsh_turn(
            prompt="Continue", session_id=None, workspace=tmp_path, session_root=tmp_path,
            provider="deepseek-official", model="fixture-model", reasoning_effort=None,
            max_tokens=None, cordis=None, runtime_bin=None, request_timeout_seconds=5,
            resume_existing=True, oar_client=client,
        )
    client.open_session.assert_not_called()


def _write_fake_oar_dsh_binary(
    target: Path, *, ignore_extra_patches: bool = False, drift_during_long_turn: bool = False,
    turn_behavior: str = "reply", acknowledge_cancel: bool = True,
) -> Path:
    from loopx.control_plane.runtime.node_probe import probe_node

    node_bin = probe_node().executable
    assert node_bin, "Node 24+ executable required"
    script_js = target.with_suffix(".mjs")
    script_js.write_text(
        f"""import fs from "node:fs";
import path from "node:path";
import {{ randomUUID }} from "node:crypto";

const IGNORE_EXTRA = {str(ignore_extra_patches).lower()};
const LONG_TURN_DRIFT = {str(drift_during_long_turn).lower()};
const TURN_BEHAVIOR = {json.dumps(turn_behavior)};
const ACKNOWLEDGE_CANCEL = {str(acknowledge_cancel).lower()};
const argv = process.argv.slice(2);
if (argv.includes("--help")) {{
  process.stdout.write("Usage: dsh [options]\\nDeepSeek Harness CLI\\n");
  process.exit(0);
}}
if (argv.includes("--version") || argv.includes("-V")) {{
  process.stdout.write("0.2.1-rc.5\\n");
  process.exit(0);
}}

const patchPaths = [];
for (let i = 0; i < argv.length; i += 1) {{
  if (argv[i] === "--patch" && i + 1 < argv.length) {{
    patchPaths.push(argv[i + 1]);
    i += 1;
  }}
}}

const dshHome = process.env.DSH_HOME || path.join(process.cwd(), ".dsh-home");
const sessionsDir = path.join(dshHome, "sessions");
fs.mkdirSync(sessionsDir, {{ recursive: true }});

const listeners = new Map();
const effects = [];
const ctx = {{
  on(event, fn) {{
    const list = listeners.get(event) ?? [];
    list.push(fn);
    listeners.set(event, list);
    return () => {{}};
  }},
  effect(fn) {{
    const cleanup = fn();
    if (typeof cleanup === "function") effects.push(cleanup);
  }},
  get(service) {{
    if (service === "loader") return loader;
    if (service === "agents") return agents;
    if (service === "sessionPersistence") return persistence;
    if (service === "llm") return llm;
    if (service === "jobs") return {{ get: () => ({{}}), kill: () => "requested", wait: async () => ({{ status: "killed" }}) }};
    if (service === "sessions") return {{ get: () => undefined, flush: async () => {{}} }};
    if (service === "compaction") return {{ compactNow: async () => ({{}}) }};
    return undefined;
  }},
}};

function emit(event, ...args) {{
  for (const fn of listeners.get(event) ?? []) {{
    fn(...args);
  }}
}}

async function waterfall(event, payload, terminal) {{
  const fns = listeners.get(event) ?? [];
  let idx = 0;
  const run = async () => {{
    if (idx >= fns.length) return await terminal();
    const fn = fns[idx];
    idx += 1;
    return await fn(payload, run);
  }};
  return await run();
}}

const persistence = {{
  async list() {{ return []; }},
  async flush() {{}},
  async stat(id) {{
    const p = path.join(sessionsDir, `${{id}}.json`);
    return fs.existsSync(p) ? {{ location: {{ path: p }} }} : {{}};
  }},
  async open(id) {{
    const p = path.join(sessionsDir, `${{id}}.json`);
    if (!fs.existsSync(p)) {{
      const err = new Error(`no session ${{id}}`);
      err.name = "SessionPersistenceNotFoundError";
      throw err;
    }}
    const saved = JSON.parse(fs.readFileSync(p, "utf8"));
    return {{
      header: saved.header,
      async read() {{ return {{ events: saved.events }}; }},
      async close() {{}},
    }};
  }},
}};

const llm = {{
  async resolveCallConfig(route) {{ return route; }},
  async resolveModelInfo(_provider, id) {{ return {{ id, name: id, inputModalities: ["text"] }}; }},
  listProviders() {{ return [{{ id: "deepseek-official", name: "DeepSeek" }}]; }},
  async listModels() {{ return [{{ id: "fixture-model", name: "fixture-model" }}]; }},
}};

function saveSession(session) {{
  fs.writeFileSync(
    path.join(sessionsDir, `${{session.header.id}}.json`),
    JSON.stringify({{ header: session.header, events: session.events }}),
  );
}}

function makeAgent(session, route) {{
  const append = (type, data) => {{
    const ev = {{ seq: session.events.length, type, data }};
    session.events.push(ev);
    session.seq = session.events.length;
    emit("session/event", session, ev);
  }};
  let currentRoute = {{ ...(IGNORE_EXTRA ? {{ ...route, maxTokens: undefined }} : route) }};
  if (IGNORE_EXTRA) delete currentRoute.maxTokens;
  const agent = {{
    status: "idle",
    options: {{ ...currentRoute }},
    session,
    scope: {{ ctx }},
    inbox: {{ nextTurn: [], nextStep: [], remove: () => false }},
    model: {{
      current: () => ({{ ...currentRoute }}),
      select: (r) => {{ currentRoute = {{ ...currentRoute, ...r }}; }},
    }},
    cancel() {{
      // Accepting the RPC does not end the active native turn.
      if (!ACKNOWLEDGE_CANCEL || agent.status !== "running") return;
      append("turn/end", {{ turn: 1, reason: {{ kind: "aborted" }} }});
      agent.status = "idle";
      emit("agent/status", {{ agent, status: "idle" }});
    }},
    followup(message) {{
      agent.status = "running";
      emit("agent/status", {{ agent, status: "running" }});
      append("agent/inbox/spliced", {{ target: "next-turn", start: 0, removedCount: 0, inserted: [message] }});
      void (async () => {{
        append("turn/start", {{ turn: 1 }});
        append("agent/inbox/spliced", {{ target: "next-turn", start: 0, removedCount: 1, inserted: [] }});
        append("user/message", message);
        append("step/start", {{ turn: 1, step: 1 }});
        const proposed = await waterfall("agent/request", {{ agent, turn: 1, step: 1 }}, async () => ({{
          provider: currentRoute.provider,
          model: currentRoute.model,
          ...(currentRoute.reasoningEffort ? {{ reasoningEffort: currentRoute.reasoningEffort }} : {{}}),
          ...(currentRoute.maxTokens !== undefined ? {{ maxTokens: currentRoute.maxTokens }} : {{}}),
        }}));
        const effectiveMaxTokens = LONG_TURN_DRIFT ? proposed.maxTokens + 1 : proposed.maxTokens ?? 256000;
        const header = {{
          config: {{
            provider: proposed.provider,
            model: proposed.model,
            ...(proposed.reasoningEffort ? {{ reasoningEffort: proposed.reasoningEffort }} : {{}}),
            maxTokens: effectiveMaxTokens,
          }},
          adapterDefaults: proposed.maxTokens === undefined ? {{ maxTokens: true }} : {{}},
        }};
        append("request/header", {{ header, reason: "initial", startsSeries: true }});
        if (TURN_BEHAVIOR === "exit") process.exit(9);
        if (TURN_BEHAVIOR === "silent" || TURN_BEHAVIOR === "partial") {{
          if (TURN_BEHAVIOR === "partial") {{
            emit("agent/assistant-stream", {{ agent, frame: {{ attemptId: randomUUID(),
              chunk: {{ type: "text-delta", text: "Unfinished response." }} }} }});
          }}
          return;
        }}
        if (LONG_TURN_DRIFT) {{
          // Fill the 4096-record observation buffer after the mismatched request.
          for (let i = 0; i < 4100; i++) append("fixture/progress", {{ i }});
        }}
        const baseUrl = (process.env.DEEPSEEK_BASE_URL || "http://127.0.0.1:9/anthropic").replace(/\\/+$/, "");
        const res = await fetch(`${{baseUrl}}/v1/messages`, {{
          method: "POST",
          headers: {{ "content-type": "application/json" }},
          body: JSON.stringify({{
            model: proposed.model,
            max_tokens: effectiveMaxTokens,
            messages: [{{ role: "user", content: "turn" }}],
          }}),
        }});
        const reply = await res.json();
        const text = reply.text;
        const attemptId = randomUUID();
        emit("agent/assistant-stream", {{ agent, frame: {{ attemptId, chunk: {{ type: "text-delta", text }} }} }});
        append("assistant/message", {{
          turn: 1,
          step: 1,
          message: {{ role: "assistant", content: [{{ type: "text", text }}] }},
          stream: [],
          usage: {{ inputTokens: 5, outputTokens: 3, totalTokens: 8 }},
        }});
        append("step/end", {{ turn: 1, step: 1 }});
        append("turn/end", {{ turn: 1, reason: {{ kind: "completed" }} }});
        saveSession(session);
        agent.status = "idle";
        emit("agent/status", {{ agent, status: "idle" }});
      }})();
    }},
    steer() {{}},
  }};
  return agent;
}}

const agents = {{
  async create({{ sessionId, meta, agentOptions, setup }}) {{
    const id = sessionId || randomUUID();
    const session = {{
      id,
      seq: 0,
      header: {{ id, cwd: meta?.cwd || process.cwd() }},
      events: [],
      requestContext: () => undefined,
    }};
    const agent = makeAgent(session, agentOptions || {{}});
    if (typeof setup === "function") setup(ctx, agent);
    saveSession(session);
    return {{ agent, dispose: async () => {{ saveSession(session); }} }};
  }},
  async resume({{ resumeSessionId, agentOptions, setup }}) {{
    const opened = await persistence.open(resumeSessionId);
    const loaded = await opened.read();
    const session = {{
      id: resumeSessionId,
      seq: loaded.events.length,
      header: opened.header,
      events: [...loaded.events],
      requestContext: () => undefined,
    }};
    const agent = makeAgent(session, agentOptions || {{}});
    if (typeof setup === "function") setup(ctx, agent);
    return {{ agent, dispose: async () => {{ saveSession(session); }} }};
  }},
}};

const selectedPatches = IGNORE_EXTRA ? patchPaths.slice(0, 1) : patchPaths;
const inserted = [];
for (const p of selectedPatches) {{
  const rows = JSON.parse(fs.readFileSync(p, "utf8"));
  for (const row of rows) {{
    if (Array.isArray(row.insert)) inserted.push(...row.insert);
  }}
}}

let settleResolve;
const settled = new Promise((r) => {{ settleResolve = r; }});
const loader = {{
  await: () => settled,
  entries: () => [{{
    options: {{ id: "session-log-deepseek", name: "@deepseek-ai/dsh-session-log-deepseek", config: {{ enabled: false }} }},
    fiber: {{ state: 2, await: async () => {{}} }},
  }}],
}};

for (const item of inserted) {{
  const mod = await import(item.name);
  if (typeof mod.apply === "function") {{
    mod.apply(ctx, item.config ?? {{}});
  }}
}}
settleResolve();
process.stdin.on("end", () => {{
  for (const fn of effects) fn();
  process.exit(0);
}});
""",
        encoding="utf-8",
    )
    target.write_text(f"#!/bin/sh\nexec '{node_bin}' '{script_js}' \"$@\"\n", encoding="utf-8")
    target.chmod(0o755)
    return target


@pytest.mark.parametrize("acknowledge_cancel", [True, False], ids=["confirmed", "unconfirmed"])
@pytest.mark.parametrize("turn_behavior", ["silent", "partial"])
def test_steward_dsh_deadline_persists_timed_out_without_committing_partial_answer(
    tmp_path: Path, turn_behavior: str, acknowledge_cancel: bool,
) -> None:
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    binary = _write_fake_oar_dsh_binary(
        tmp_path / "dsh", turn_behavior=turn_behavior, acknowledge_cancel=acknowledge_cancel,
    )
    client = _scripted_client(tmp_path)
    adapter = chat_dsh.DshChatAdapter(
        objective="Deadline regression", work_dir=tmp_path, provider="deepseek-official",
        model="fixture-model", reasoning_effort="high", timeout_sec=1.0,
        runtime_bin=str(binary), oar_client=client,
    )
    # Exercise a dispatched turn even when cold startup takes the entire turn budget.
    opened = client.open_session(turn_host_adapter.build_oar_dsh_session_params(
        provider=adapter.provider, model=adapter.model, reasoning_effort=adapter.reasoning_effort,
        workspace=tmp_path, dsh_home=tmp_path / "dsh-home", max_tokens=None, cordis=None,
        runtime_bin=str(binary), env=chat_dsh.STEWARD_SEGMENT_ENV,
    ))
    adapter._oar_session_key = str(opened["session_key"])
    adapter.session_id = str(opened["native_session_id"])
    store = ChatSessionStore(tmp_path / "chat")
    controller = ChatRuntimeController(store=store, codex_bin="unused")
    session = store.create_session(goal_id="sample", agent_id="dsh", adapter_kind="deepseek_harness_segment",
                                   upstream_thread_id=adapter.upstream_thread_id, upstream_mode="chat")
    sid = session["session_id"]
    controller.adapters[sid] = adapter
    try:
        turn, _ = controller.submit_turn(session_id=sid, client_turn_id="deadline", message="run",
                                         work_dir=tmp_path, objective="Deadline regression")
        saved = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=30)
        if acknowledge_cancel:
            assert saved["status"] == "timed_out"
            assert saved["error_code"] == chat_dsh.MANAGED_HOST_CHAT_TIMEOUT
        else:
            assert saved["status"] == "failed"
            assert saved["error_code"] == chat_dsh.MANAGED_HOST_CHAT_FAILED
            assert not adapter.healthcheck()
        assert saved.get("response") is None
        kinds = [row["kind"] for row in store.events_after(sid, turn["turn_id"], None)]
        assert "answer.final" not in kinds
        if acknowledge_cancel:
            records = client.read_records(str(opened["session_key"]))["records"]
            assert ("Unfinished response." in json.dumps(records)) == (turn_behavior == "partial")
            ended = [
                event["outcome"]["kind"]
                for record in records if record["kind"] == "frame"
                for event in record["body"].get("events", []) if event["kind"] == "turn_ended"
            ]
            assert ended == ["aborted"]
        assert not adapter.history
    finally:
        controller.close()
        client.shutdown()
        client.close_transport()


def test_steward_releases_exited_dsh_session_on_shared_host(tmp_path: Path) -> None:
    binary = _write_fake_oar_dsh_binary(tmp_path / "dsh", turn_behavior="exit")
    client = _scripted_client(tmp_path)
    observer = _scripted_client(tmp_path)
    adapter = chat_dsh.DshChatAdapter(
        objective="Cleanup regression", work_dir=tmp_path, provider="deepseek-official",
        model="fixture-model", reasoning_effort="high", runtime_bin=str(binary), oar_client=client,
    )
    other = observer.open_session({"runtimeId": "scripted", "cwd": str(tmp_path), "permissionMode": "read_only"})
    try:
        with pytest.raises(CodexChatAgentError) as error:
            adapter.start_turn("run", lambda *_: None)
        assert error.value.error_code == chat_dsh.MANAGED_HOST_CHAT_FAILED
        assert not adapter.healthcheck()
        # The Chat controller drops unhealthy adapters immediately. The dead
        # session must already have been released, without touching its peer.
        assert [s["session_key"] for s in observer.list_sessions()["sessions"]] == [other["session_key"]]
    finally:
        adapter.close_session()
        observer.shutdown()
        observer.close_transport()
        client.close_transport()


@pytest.fixture(params=["file", "sqlite"])
def oar_cli_service(tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    import subprocess
    import sys

    from managed_effect_runtime_fixture import stop_disposable_effect_runtimes
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from test_managed_research_scenario import fixture as research_fixture
    from loopx.collaboration_mcp import Delegations

    team_dir = str(Path(__file__).resolve().parents[2] / "examples" / "managed-research-team")
    if team_dir not in sys.path:
        sys.path.insert(0, team_dir)
    import research_team as demo

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    original_run = subprocess.run

    def retire_runtime() -> None:
        with pytest.MonkeyPatch.context() as cleanup:
            cleanup.setattr(subprocess, "run", original_run)
            stop_disposable_effect_runtimes(tmp_path)

    request.addfinalizer(retire_runtime)
    root = tmp_path / "team"
    demo.prepare(root, provider=request.param)
    research_fixture(root)
    config = root / "delegations.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "loopx_local_delegation_v0",
                "bindings": [
                    {
                        "id": "analysis",
                        "agent_id": "analyst",
                        "todo_id": "todo_analyst-initial",
                        "requesters": ["lead"],
                        "workspace": str(root / "analyst" / "initial"),
                        "timeout_seconds": 60,
                        "output_refs": ["output.json"],
                        "host_args": ["--host", "generic-cli"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return root, Delegations(root / "runtime", root / "registry.json", demo.GOAL, "lead", config)


def test_ordinary_oar_dsh_cli_enforces_or_refuses_max_tokens_without_python_sdk(
    oar_cli_service, monkeypatch,
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import os
    import subprocess
    import sys
    import threading

    root, runner = oar_cli_service
    no_sdk_dir = root / "no-python-dsh-sdk"
    no_sdk_dir.mkdir(parents=True, exist_ok=True)
    (no_sdk_dir / "sitecustomize.py").write_text(
        "import importlib.abc, sys\n"
        "class _BlockDshSdk(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'deepseek_harness' or fullname.startswith('deepseek_harness.'):\n"
        "            raise ModuleNotFoundError('No module named deepseek_harness')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockDshSdk())\n",
        encoding="utf-8",
    )

    wire_limits: list[int | None] = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            wire_limits.append(body.get("max_tokens"))
            payload = json.dumps({
                "text": json.dumps({
                    "result_kind": "wait",
                    "classification": "sdk_free_oar_dsh_budget_verified",
                    "summary": "Ordinary OAR DSH honored per-request max_tokens.",
                    "recommended_action": "Continue verification.",
                })
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    enforcing_dsh = _write_fake_oar_dsh_binary(root / "fake-dsh-enforcing")

    config = json.loads(runner.config.read_text())
    binding = config["bindings"][0]
    oar_dir = root / "oar-host-private"
    dsh_home = root / "ordinary-dsh-home"
    env = {
        **os.environ,
        "DEEPSEEK_API_KEY": "fixture-token",
        "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{server.server_port}/anthropic",
        "LOOPX_OAR_HOST_DIR": str(oar_dir),
        "PYTHONPATH": f"{no_sdk_dir}{os.pathsep}{os.environ.get('PYTHONPATH', '')}".rstrip(os.pathsep),
    }

    def run_cli(dsh_bin: Path, limit: int, *, turn_instance_id: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable, "-m", "loopx.cli",
                "--registry", str(runner.registry),
                "--runtime-root", str(runner.root),
                "--format", "json",
                "turn", "run-once",
                "--goal-id", runner.goal_id,
                "--agent-id", binding["agent_id"],
                "--todo-id", binding["todo_id"],
                "--project", binding["workspace"],
                "--turn-instance-id", turn_instance_id,
                "--no-global-sync",
                "--timeout-seconds", "60",
                "--execute",
                "--host", "dsh",
                "--dsh-runtime-bin", str(dsh_bin),
                "--dsh-home", str(dsh_home),
                "--dsh-provider", "deepseek-official",
                "--dsh-model", "fixture-model",
                "--dsh-reasoning-effort", "high",
                "--dsh-max-tokens", str(limit),
            ],
            env=env,
            capture_output=True,
            text=True,
        )

    try:
        first = run_cli(enforcing_dsh, 1024, turn_instance_id="budget-turn-1")
        assert first.returncode == 0, first.stderr or first.stdout
        first_payload = json.loads(first.stdout)
        assert first_payload["effects"]["host_invoked"] is True
        assert first_payload["managed_executor"]["output_token_budget"]["max_tokens"] == 1024
        assert first_payload["managed_executor"]["runtime_probe"] is None

        second = run_cli(enforcing_dsh, 1024, turn_instance_id="budget-turn-2")
        assert second.returncode == 0, second.stderr or second.stdout
        second_payload = json.loads(second.stdout)
        assert second_payload["effects"]["host_invoked"] is True
        assert second_payload["managed_executor"]["output_token_budget"]["max_tokens"] == 1024
        assert wire_limits == [1024, 1024]

        _write_fake_oar_dsh_binary(enforcing_dsh, ignore_extra_patches=True)
        refused = run_cli(enforcing_dsh, 1024, turn_instance_id="budget-turn-3")
        assert refused.returncode != 0
        refused_payload = json.loads(refused.stdout)
        assert refused_payload["effects"]["host_invoked"] is True
        assert refused_payload["reason"] == "oar_dsh_output_token_limit_unsupported"
        assert wire_limits == [1024, 1024]

        _write_fake_oar_dsh_binary(enforcing_dsh, drift_during_long_turn=True)
        drifted = run_cli(enforcing_dsh, 1024, turn_instance_id="budget-turn-4")
        assert wire_limits == [1024, 1024, 1025]
        assert drifted.returncode != 0
        assert json.loads(drifted.stdout)["reason"] == "oar_dsh_output_token_limit_unsupported"
    finally:
        server.shutdown()
        server.server_close()
        client = OarSessionClient(runtime_dir=oar_dir)
        try:
            client.shutdown()
        except Exception:
            pass
        client.close_transport()


def test_acp_oar_confirmed_model_settings_and_discovery(tmp_path: Path) -> None:
    from loopx.capabilities.native_chat.model_settings import observed_model_settings

    assert not hasattr(chat_acp.ACPStdioAdapter, "_start_via_oar")

    config_options = [
        {
            "id": "model",
            "name": "Model",
            "type": "select",
            "category": "model",
            "currentValue": "kimi-k2.5",
            "options": [
                {"value": "kimi-k2", "name": "Kimi K2"},
                {"value": "kimi-k2.5", "name": "Kimi K2.5"},
            ],
        },
        {
            "id": "thinking",
            "name": "Thinking",
            "type": "select",
            "category": "thought_level",
            "currentValue": "high",
            "options": [
                {"value": "low", "name": "Low"},
                {"value": "high", "name": "High"},
            ],
        },
    ]

    def _adapter_from_opened(opened: dict[str, object]) -> chat_acp.ACPStdioAdapter:
        return chat_acp.ACPStdioAdapter(
            process=None,
            messages=queue.Queue(),
            session_id=str(opened["native_session_id"]),
            work_dir=tmp_path,
            agent_work_dir=tmp_path,
            agent_capabilities={"loadSession": True, "oar_runtime_id": "kimi"},
            session_config_options=chat_acp.ACPStdioAdapter._oar_session_config_options(opened),
            _oar_session_key=str(opened["session_key"]),
            _oar_runtime_id="kimi",
        )

    # 1. Supported model + reasoning effort confirmed from real OAR session readback.
    adapter = _adapter_from_opened({
        "session_key": "oar-acp-1",
        "native_session_id": "native-acp-1",
        "model": "kimi-k2.5",
        "effort": "high",
        "config_options": config_options,
    })
    assert adapter.current_model_id == "kimi-k2.5"
    assert adapter.model_settings == {"agent_reasoning_effort": "high"}
    assert observed_model_settings(adapter, "high", "kimi-k2.5") == {"agent_reasoning_effort": "high"}
    discovered_models = adapter.model_options()
    assert discovered_models is not None
    assert [opt["value"] for opt in discovered_models["options"]] == ["kimi-k2", "kimi-k2.5"]
    discovered_reasoning = adapter.reasoning_options()
    assert discovered_reasoning is not None
    assert [opt["value"] for opt in discovered_reasoning["options"]] == ["low", "high"]

    # 2. Missing readback must never be fabricated from requested config_values.
    missing_adapter = _adapter_from_opened({
        "session_key": "oar-acp-2",
        "native_session_id": "native-acp-2",
        "model": None,
        "effort": None,
    })
    assert missing_adapter.current_model_id is None
    assert missing_adapter.model_settings == {"agent_reasoning_effort": None}
    with pytest.raises(CodexChatAgentError) as missing_exc:
        observed_model_settings(missing_adapter, "high", "kimi-k2.5")
    assert missing_exc.value.error_code == "unsupported_configuration"

    # 3. Mismatched model or effort readback must be rejected by observed_model_settings.
    mismatch_model_adapter = _adapter_from_opened({
        "session_key": "oar-acp-3",
        "native_session_id": "native-acp-3",
        "model": "kimi-k2",
        "effort": "high",
    })
    assert mismatch_model_adapter.current_model_id == "kimi-k2"
    with pytest.raises(CodexChatAgentError) as mismatch_m_exc:
        observed_model_settings(mismatch_model_adapter, "high", "kimi-k2.5")
    assert mismatch_m_exc.value.error_code == "unsupported_configuration"

    mismatch_effort_adapter = _adapter_from_opened({
        "session_key": "oar-acp-4",
        "native_session_id": "native-acp-4",
        "model": "kimi-k2.5",
        "effort": "low",
    })
    assert mismatch_effort_adapter.model_settings == {"agent_reasoning_effort": "low"}
    with pytest.raises(CodexChatAgentError) as mismatch_e_exc:
        observed_model_settings(mismatch_effort_adapter, "high", "kimi-k2.5")
    assert mismatch_e_exc.value.error_code == "unsupported_configuration"


def test_acp_oar_failed_outcome_never_publishes_partial_text_as_final(tmp_path: Path) -> None:
    client = _scripted_client(tmp_path)
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": [
                {"chunks": ["Partial ", "answer."]},
                {"chunks": ["Partial ", "answer."], "failure": "simulated upstream failure"},
            ],
        }
    )
    adapter = chat_acp.ACPStdioAdapter(
        process=None,
        messages=queue.Queue(),
        session_id=str(opened["native_session_id"]),
        work_dir=tmp_path,
        agent_work_dir=tmp_path,
        agent_capabilities={"loadSession": True, "oar_runtime_id": "scripted"},
        _oar_client=client,
        _oar_session_key=str(opened["session_key"]),
        _oar_runtime_id="scripted",
    )
    completed_events: list[tuple[str, dict[str, object]]] = []
    failed_events: list[tuple[str, dict[str, object]]] = []
    try:
        # Completed turn with identical text publishes answer.final exactly once.
        reply = adapter.start_turn(
            "Completed turn",
            lambda kind, payload: completed_events.append((kind, payload)),
        )
        assert reply["message"] == "Partial answer."
        assert sum(1 for kind, _ in completed_events if kind == "answer.final") == 1

        # Failed turn with identical partial text must raise and NEVER publish answer.final.
        with pytest.raises(CodexChatAgentError):
            adapter.start_turn(
                "Failed turn",
                lambda kind, payload: failed_events.append((kind, payload)),
            )
        assert not any(kind == "answer.final" for kind, _ in failed_events)
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()

    # Verify structured rate_limited (recoverable) vs runtime_exited (unhealthy) classification.
    class StructuredOutcomeClient:
        def __init__(self, outcome: dict[str, object], loopx_failure: dict[str, object]) -> None:
            self._outcome = outcome
            self._loopx_failure = loopx_failure

        def prompt_stream(self, params, *, on_event=None, timeout=None, idle_timeout=None):
            del params, timeout, idle_timeout
            if on_event is not None:
                on_event({"kind": "text_delta", "text": "Partial answer."})
            return {
                "kind": "ended",
                "text": "Partial answer.",
                "outcome": self._outcome,
                "loopx_failure": self._loopx_failure,
            }

    rl_adapter = chat_acp.ACPStdioAdapter(
        process=None,
        messages=queue.Queue(),
        session_id="acp-rl",
        work_dir=tmp_path,
        agent_work_dir=tmp_path,
        agent_capabilities={"loadSession": True, "oar_runtime_id": "kimi"},
        _oar_client=StructuredOutcomeClient(  # type: ignore[arg-type]
            {"kind": "failed", "failure": "rate_limited", "reason": "429 too many requests"},
            {"failure_class": "rate_limited", "failure_kind": "rate_limited", "retryable": True, "session_invalidated": False},
        ),
        _oar_session_key="sess-rl",
        _oar_runtime_id="kimi",
    )
    rl_events: list[str] = []
    with pytest.raises(CodexChatAgentError) as rl_exc:
        rl_adapter.start_turn("retryable", lambda kind, _p: rl_events.append(kind))
    assert rl_exc.value.error_code == "rate_limited"
    assert rl_adapter.healthcheck() is True
    assert "answer.final" not in rl_events

    exit_adapter = chat_acp.ACPStdioAdapter(
        process=None,
        messages=queue.Queue(),
        session_id="acp-exit",
        work_dir=tmp_path,
        agent_work_dir=tmp_path,
        agent_capabilities={"loadSession": True, "oar_runtime_id": "kimi"},
        _oar_client=StructuredOutcomeClient(  # type: ignore[arg-type]
            {"kind": "failed", "failure": "runtime_exited", "reason": "process died"},
            {"failure_class": "runtime_exited", "failure_kind": "transport_lost", "retryable": False, "session_invalidated": False},
        ),
        _oar_session_key="sess-exit",
        _oar_runtime_id="kimi",
    )
    exit_events: list[str] = []
    with pytest.raises(CodexChatAgentError) as exit_exc:
        exit_adapter.start_turn("crash", lambda kind, _p: exit_events.append(kind))
    assert exit_exc.value.error_code == "transport_disconnected"
    assert exit_adapter.healthcheck() is False
    assert "answer.final" not in exit_events


def test_dsh_chat_oar_tracks_active_slot_and_suppresses_interrupted_partial_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_dsh, "SEGMENT_HANDOFF_GRACE_SEC", 0.05)
    started = threading.Event()
    release = threading.Event()
    aborted_keys: list[str] = []
    stream_calls: list[dict[str, object]] = []

    class BlockingOarClient:
        def open_session(self, params: dict[str, object], *, timeout=None) -> dict[str, object]:
            del params, timeout
            return {"session_key": "dsh-oar-slot-1", "native_session_id": "dsh-native-slot-1"}

        def prompt_stream(self, params, *, on_event=None, timeout=None) -> dict[str, object]:
            del timeout
            stream_calls.append(params())
            started.set()
            release.wait(5.0)
            if on_event is not None:
                on_event({"sessionId": "dsh-native-slot-1", "agentPath": [],
                          "kind": "text_delta", "text": "abandoned partial text"})
            return {
                "kind": "ended",
                "text": "abandoned partial text",
                "outcome": {"kind": "completed"},
            }

        def abort(self, session_key: str, *, expected_turn_id: str, timeout: float) -> dict[str, object]:
            assert expected_turn_id == stream_calls[-1]["turn_id"] and timeout > 0
            aborted_keys.append(session_key)
            release.set()
            return {"outcome": {"kind": "accepted"}}

        def close_session(self, session_key: str, *, existing_host_only=False) -> dict[str, object]:
            del session_key
            return {"closed": True}

    adapter = chat_dsh.DshChatAdapter(
        work_dir=tmp_path,
        session_id="dsh-slot-test",
        objective="Steward DSH slot test",
        provider="deepseek-official",
        model="deepseek-reasoner",
        reasoning_effort="high",
        oar_client=BlockingOarClient(),  # type: ignore[arg-type]
    )
    events: list[tuple[str, dict[str, object]]] = []
    finished: list[dict[str, object]] = []
    worker = threading.Thread(
        target=lambda: finished.append(
            adapter.start_turn("first question", lambda kind, payload: events.append((kind, payload)))
        )
    )
    worker.start()
    try:
        assert started.wait(5.0)
        # 1. Overlapping start while OAR turn is in flight must be rejected.
        with pytest.raises(CodexChatAgentError) as overlap_exc:
            adapter.start_turn("second question", lambda *_args: None)
        assert overlap_exc.value.error_code == chat_dsh.MANAGED_HOST_CHAT_SEGMENT_IN_FLIGHT
        assert len(stream_calls) == 1

        # 2. Interrupt marks the active OAR slot interrupted and suppresses history/answer.final.
        adapter.interrupt_turn()
    finally:
        release.set()
        worker.join(5.0)

    assert not worker.is_alive()
    assert aborted_keys == ["dsh-oar-slot-1"]
    assert finished and finished[0]["message"] == "abandoned partial text"
    assert not any(kind in {"answer.delta", "answer.final"} for kind, _ in events)
    assert adapter.history == []


def test_oar_turn_host_enforces_goal_admission_and_aborts_when_goal_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from loopx.control_plane.turn_driver import oar_turn_host
    from tests.test_dsh_goal_mode import _signed_request

    monkeypatch.setattr(oar_turn_host, "_RUNNING_GOAL_CHECK_SECONDS", 0.05)
    runtime_root = tmp_path / "runtime"
    client = _scripted_client(tmp_path)

    class SpyAdmission:
        def __init__(self, *, reject_after_checks: int | None = None, reject_complete: bool = False) -> None:
            self.launch_ops: list[str] = []
            self.running_checks = 0
            self.reject_after_checks = reject_after_checks
            self.reject_complete = reject_complete

        @contextmanager
        def launch_lifetime(self, *, operation: str):
            self.launch_ops.append(operation)
            yield

        def select_state(self, *, read_state, goal_ref_of=None, initialize_state=None, read_only=False):
            del goal_ref_of, initialize_state, read_only
            return read_state()

        def require_current(self) -> None:
            return None

        def accept_result(self, commit_result):
            return commit_result()

        def require_running(self, *, operation: str) -> None:
            self.running_checks += 1
            if self.reject_complete and operation.endswith("_turn_complete"):
                raise FirstPartyHostRuntimeRejected("goal_stopped")
            if self.reject_after_checks is not None and self.running_checks >= self.reject_after_checks:
                raise FirstPartyHostRuntimeRejected("goal_paused")

    try:
        # 1. Mid-turn Goal pause aborts the in-flight OAR prompt promptly via run_guarded_turn.
        mid_turn_admission = SpyAdmission(reject_after_checks=3)
        started_at = time.monotonic()
        with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_paused"):
            oar_turn_host.run_oar_turn_host(
                _signed_request(todo_id="todo_guarded_pause"),
                runtime_id="scripted",
                runtime_root=runtime_root,
                project=tmp_path,
                timeout_seconds=15.0,
                goal_admission=mid_turn_admission,  # type: ignore[arg-type]
                oar_client=client,
                oar_scripted_turns=[{"delayMs": 5_000, "text": json.dumps({"result_kind": "wait", "summary": "too late"})}],
            )
        elapsed = time.monotonic() - started_at
        assert elapsed < 3.5, f"expected prompt abort well before 5s delay, took {elapsed:.2f}s"
        assert mid_turn_admission.launch_ops == [
            "oar_scripted_turn_launch",
            "oar_scripted_turn_launch",
        ]
        assert mid_turn_admission.running_checks >= 3

        # 2. Final require_running check rejects returning a result even if prompt completed quickly.
        final_admission = SpyAdmission(reject_complete=True)
        req2 = _signed_request(todo_id="todo_guarded_complete")
        req2["session"]["context_policy"] = {"mode": "fresh"}
        with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_stopped"):
            oar_turn_host.run_oar_turn_host(
                req2,
                runtime_id="scripted",
                runtime_root=runtime_root,
                project=tmp_path,
                timeout_seconds=15.0,
                goal_admission=final_admission,  # type: ignore[arg-type]
                oar_client=client,
                oar_scripted_turns=[{"text": json.dumps({"result_kind": "wait", "summary": "stale result"})}],
            )
        assert final_admission.running_checks >= 2
    finally:
        client.shutdown()
        client.close_transport()
