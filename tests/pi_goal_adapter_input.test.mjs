import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { promises as fs } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createRequire, registerHooks, syncBuiltinESMExports } from "node:module";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createBindingStore, sessionKey } from "../loopx/hosts/pi/pi-goal-loop-runtime.mjs";

// Actual adapter and durable binding; SDK/UI and CLI admission are synthetic.
// Pi's input contract delivers queued steer/followUp without before_agent_start.
registerHooks({
  resolve(specifier, context, next) {
    if (["typebox", "@earendil-works/pi-ai", "@earendil-works/pi-tui"].includes(specifier))
      return { url: "pi-input-test:sdk", shortCircuit: true };
    return next(specifier, context);
  },
  load(url, context, next) {
    if (url === "pi-input-test:sdk") return {
      format: "module", shortCircuit: true,
      source: "export const Type = new Proxy({}, {get: () => () => ({})}); export const StringEnum = () => ({}); export class Text {}",
    };
    return next(url, context);
  },
});
let cliReply;
const childProcess = createRequire(import.meta.url)("node:child_process");
childProcess.execFile = Object.assign(() => {}, {
  [Symbol.for("nodejs.util.promisify.custom")]: async (_binary, args) => ({
    stdout: JSON.stringify(await cliReply(args)),
  }),
});
syncBuiltinESMExports();
const { default: extension } = await import("../loopx/hosts/pi/loopx-goal.ts");

async function harness(t, { prime = true } = {}) {
  const directory = await mkdtemp(path.join(os.tmpdir(), "pi-owner-input-"));
  const file = path.join(directory, "session.jsonl");
  const commands = new Map(), tools = new Map(), events = new Map();
  const outgoing = [], notices = [];
  const delivery = Promise.withResolvers();
  let idle = true, probes = 0;
  cliReply = args => {
    if (args.includes("should-run")) {
      probes += 1;
      return { ok: true, should_run: true };
    }
    return {
      goal_id: "synthetic-goal", project: "synthetic-project",
      project_connection: { registry: "synthetic-registry", connection_state: "connected" },
      host_loop_activation: {
        activation_allowed: true, agent_id: "synthetic-agent",
        available_capabilities: ["task_lease_v0"],
      },
    };
  };
  const pi = {
    registerCommand: (name, command) => commands.set(name, command),
    registerTool: tool => tools.set(tool.name, tool),
    registerEntryRenderer() {}, appendEntry() {},
    on: (name, handler) => events.set(name, handler),
    sendUserMessage: text => { outgoing.push(text); if (text === "Synthetic task body") delivery.resolve(text); },
  };
  extension(pi);
  const ctx = {
    cwd: directory, isIdle: () => idle,
    sessionManager: { getSessionFile: () => file, getSessionId: () => "synthetic-session" },
    ui: { setWidget() {}, notify: (message, kind) => notices.push({message, kind}) },
  };
  const emit = (name, event = {}) => events.get(name)?.({type: name, ...event}, ctx);
  const command = text => commands.get("loopx").handler(text, ctx);
  const store = createBindingStore(directory);
  const read = () => store.read(sessionKey(file));
  const settle = async () => { idle = true; await emit("agent_settled"); };
  t.after(async () => {
    await emit("session_shutdown");
    await rm(directory, {recursive: true, force: true});
  });
  await command("Continue the synthetic task");
  const packet = JSON.parse(outgoing.shift());
  const result = await tools.get("loopx_goal_activate").execute("test", {
    activationToken: packet.pi_session_authority.token, objective: "Synthetic task body",
  }, undefined, undefined, ctx);
  assert.equal(JSON.parse(result.content[0].text).ok, true);
  if (prime) {
    await settle();
    const prompt = outgoing.shift();
    assert.equal(prompt, "Synthetic task body");
    await emit("input", {source: "extension", text: prompt});
    await emit("before_agent_start", {messageType: "user", prompt});
    assert.equal((await read()).autoResume, true);
  }
  notices.length = 0;
  return {directory, ctx, delivery, emit, command, read, settle, outgoing, notices,
    restart: async () => { await emit("session_shutdown"); extension(pi); },
    busy: () => { idle = false; }, probes: () => probes};
}

async function saveCapture(directory, name, data) {
  const file = path.join(directory, name);
  const raw = JSON.stringify(data);
  await fs.writeFile(file, raw, {mode: 0o600});
  const ref = {path: file, sha256: createHash("sha256").update(raw).digest("hex")};
  const reader = file + ".reader.json";
  const reference = {schema_version: "context_capture_read_reference_v1", ...ref};
  await fs.writeFile(reader, JSON.stringify(reference), {mode: 0o600});
  return {ref, reader, reference};
}

const scope = {goal_id: "synthetic-goal", agent_id: "synthetic-agent"};
const delta = {mode: "delta", continuity_basis: "captured_file"};

for (const outcome of ["current", "stop", "foreign", "foreignRef", "admitted", "stale", "tampered"]) {
  test(`Pi uses only the pinned current quota decision after a file delta (${outcome})`, async t => {
    const h = await harness(t, {prime: false});
    const current = await saveCapture(h.directory, "current", {
      ok: true, should_run: true, goal_id: scope.goal_id,
      agent_identity: {agent_id: outcome === "foreign" ? "other" : scope.agent_id},
      ...(outcome === "foreignRef" ? {goal_ref: {goal_id: "other", goal_instance_id: "ginst_" + "b".repeat(32)}} : {}),
      ...(outcome === "admitted" ? {heartbeat_receipt: {turn_instance_id: "prior"}} : {}),
      ...(outcome === "stop" ? {scheduler_hint: {action: "stop_until_explicit_resume"}} : {}),
    });
    const wire = await saveCapture(h.directory, "delta", {schema_version: "context_delivery_v1", ...delta,
      target: scope, recovery: current.ref, changes: {}});
    if (outcome === "tampered") await fs.appendFile(current.ref.path, " ");
    const stale = await saveCapture(h.directory, "baseline", {ok: true, should_run: true, ...scope});
    let calls = 0;
    cliReply = () => {
      calls++;
      return {schema_version: "context_capture_navigation_v1", ...delta, ok: true,
        reference_file: wire.reader, baseline_reference: {reference_file: stale.reader},
        recovery: {reference_file: outcome === "stale" ? stale.reader : current.reader}};
    };
    const before = await h.read();
    await h.settle();
    assert.equal(calls, 1);
    if (outcome === "foreignRef") assert.deepEqual(await h.read(), before);
    assert.deepEqual(h.outgoing, outcome === "current" ? ["Synthetic task body"] : []);
  });
}

for (const transport of ["delta", "reference", "navigation", "direct", "nonzero"]) {
  for (const [identity, target] of Object.entries({
    current: {...scope, goal_ref: {goal_id: scope.goal_id, goal_instance_id: "ginst_" + "a".repeat(32)}},
    conflictingRef: {...scope, goal_ref: {goal_id: "other-goal", goal_instance_id: "ginst_" + "a".repeat(32)}},
    otherGoal: {...scope, goal_id: "other-goal"}, otherAgent: {...scope, agent_id: "other-agent"},
  })) {
    for (const terminal of [false, true]) {
      test(`Pi stop ownership: ${transport} ${identity} ${terminal ? "terminal" : "pause"}`, async t => {
        const h = await harness(t, {prime: false});
        const before = await h.read();
        const stop = terminal ? {
          effective_action: "terminal_no_followup",
          goal_frontier_projection: {
            terminal_state: {schema_version: "goal_terminal_state_v0", kind: "no_followup",
              derived: true, source: "validated_goal_closure"},
            source_completeness: {schema_version: "goal_terminal_source_completeness_v0",
              user_todos: "valid", agent_todos: "valid"},
          },
        } : {scheduler_hint: {action: "stop_until_explicit_resume"}};
        let reply = {ok: true, should_run: false, ...target, ...stop};
        if (["delta", "reference", "navigation"].includes(transport)) {
          const current = await saveCapture(h.directory, "current", {
            ok: true, should_run: false, goal_id: target.goal_id, agent_identity: {agent_id: target.agent_id},
            goal_ref: target.goal_ref, ...stop,
          });
          reply = transport === "navigation"
            ? {schema_version: "context_capture_navigation_v1", ok: true, reference_file: current.reader}
            : current.reference;
          if (transport === "delta") {
            // Both files agree, even when the decision belongs to a different session.
            const wire = await saveCapture(h.directory, "delta", {schema_version: "context_delivery_v1",
              ...delta, target: {goal_id: target.goal_id, agent_id: target.agent_id},
              recovery: current.ref, changes: {}});
            reply = {schema_version: "context_capture_navigation_v1", ...delta, ok: true,
              reference_file: wire.reader, recovery: {reference_file: current.reader}};
          }
        }
        let calls = 0;
        cliReply = () => {
          calls++;
          if (transport === "nonzero") throw Object.assign(new Error("denied"), {code: 1, stdout: JSON.stringify(reply)});
          return reply;
        };
        await h.settle();
        assert.equal(calls, 1);
        assert.deepEqual(h.outgoing, []);
        const after = await h.read();
        assert.equal(after.autoResume, identity !== "current");
        assert.equal(after.terminal, identity === "current" && terminal);
        if (identity !== "current") assert.deepEqual(after, before);
      });
    }
  }
}

function workbenchEnvironment(t) {
  const keys = ["LOOPX_WORKBENCH_PI_PROCESS_OWNER", "LOOPX_WORKBENCH_PI_THREAD",
    "LOOPX_WORKBENCH_PI_WAKE", "LOOPX_WORKBENCH_PI_PENDING_INPUT"];
  const previous = keys.map(k => process.env[k]);
  t.after(() => keys.forEach((k, i) => {
    if (previous[i] == null) delete process.env[k];
    else process.env[k] = previous[i];
  }));
  process.env.LOOPX_WORKBENCH_PI_PROCESS_OWNER = "hub";
  process.env.LOOPX_WORKBENCH_PI_THREAD = "thread";
  delete process.env.LOOPX_WORKBENCH_PI_WAKE;
  delete process.env.LOOPX_WORKBENCH_PI_PENDING_INPUT;
}

test("Workbench shutdown cancels a queue wait even if the pending check fires after withdrawal", async t => {
  workbenchEnvironment(t);
  const h = await harness(t, {prime: false});
  const marker = path.join(h.directory, "queued");
  process.env.LOOPX_WORKBENCH_PI_PENDING_INPUT = marker;
  await fs.writeFile(marker, "");
  await h.restart();
  h.ctx.mode = "rpc";
  const check = Promise.withResolvers();
  t.mock.method(globalThis, "setTimeout", callback => {
    check.resolve(callback);
    return {unref() {}};
  });
  await h.settle();
  const retry = await check.promise;
  assert.equal(h.probes(), 0);
  await h.emit("session_shutdown");
  await fs.unlink(marker);
  await retry();
  assert.equal(h.probes(), 0);
  assert.deepEqual(h.outgoing, []);
  assert.equal((await h.read()).autoResume, true);
});

test("Workbench restart restores only the original RPC session timer and calls Quota before the next message", async t => {
  workbenchEnvironment(t);
  const h = await harness(t, {prime: false});
  const normal = cliReply;
  cliReply = () => ({ should_run: false, scheduler_hint: {
    action: "backoff_until_state_change", cold_path_detail: { local_scheduler: { recommended_interval_minutes: 3 } },
  } });
  await h.settle();
  const state = await h.read();
  assert.equal(state.pendingWake.threadId, "thread");
  const wake = { ...state.pendingWake, sessionKey: state.sessionKey, sessionId: "synthetic-session" };
  cliReply = normal;
  const timers = [];
  t.mock.method(globalThis, "setTimeout", (callback, ms) => {
    timers.push({callback, ms});
    return {unref() {}};
  });
  h.ctx.mode = "rpc";
  for (const change of [{sessionKey: "wrong"}, {sessionId: "wrong"}, {generation: 999}, {agentId: "other"}, {dueAt: 42}]) {
    process.env.LOOPX_WORKBENCH_PI_WAKE = JSON.stringify({...wake, ...change});
    await h.restart();
    await h.emit("session_start");
    assert.equal(timers.length, 0);
  }
  process.env.LOOPX_WORKBENCH_PI_WAKE = JSON.stringify(wake);
  await h.restart();
  await h.emit("session_start");
  await h.emit("session_start");
  assert.equal(h.probes(), 0);
  assert.equal(h.outgoing.length, 0);
  assert.equal(timers.length, 1);
  assert.ok(timers[0].ms > 0 && timers[0].ms <= 180_000);
  await timers[0].callback();
  assert.equal(h.probes(), 1);
  assert.deepEqual(h.outgoing, ["Synthetic task body"]);
  assert.equal((await h.read()).pendingWake, null);
});

test("RPC settlement releases the hub before a quota probe finishes and honors intervening input",
  {timeout: 5000}, async t => {
    const h = await harness(t, {prime: false});
    h.ctx.mode = "rpc";
    const admitted = Promise.withResolvers();
    const checking = Promise.withResolvers();
    const normal = cliReply;
    cliReply = async args => {
      checking.resolve();
      await admitted.promise;
      return normal(args);
    };
    const first = h.settle();
    await checking.promise;
    await first;
    await h.emit("input", {source: "rpc", text: "Check sample B"});
    cliReply = normal;
    admitted.resolve();
    await h.settle();
    assert.equal(await h.delivery.promise, "Synthetic task body");
    assert.equal(h.probes(), 2);
    assert.equal(h.outgoing.length, 1);
    assert.equal((await h.read()).autoResume, true);
  });

for (const source of ["interactive", "rpc"]) {
  for (const streamingBehavior of ["steer", "followUp"]) {
    test(source + " " + streamingBehavior + " keeps autoResume armed after normal stopReason=stop", async t => {
      const h = await harness(t);
      h.busy();
      const before = await h.read();
      const input = {source, streamingBehavior, text: "Inspect the synthetic result"};
      assert.deepEqual(await h.emit("input", input), {action: "continue"});
      const afterInput = await h.read();
      assert.equal(afterInput.autoResume, true);
      assert.equal(afterInput.generation, before.generation);
      assert.equal(afterInput.pauseReason, "");
      // Normal turn completion after compaction/in-band guidance keeps autoResume armed.
      await h.emit("session_compact", {reason: "overflow", willRetry: true});
      await h.emit("agent_end", {messages: [{role: "assistant", stopReason: "stop"}]});
      const probes = h.probes();
      await h.settle();
      assert.equal(h.probes(), probes + 1);
      assert.equal(h.outgoing.length, 1);
    });
  }

  test(source + " input identical to the injected body preserves autoResume without pause spam", async t => {
    const h = await harness(t);
    const before = await h.read();
    await h.emit("input", {source, text: before.lastInjectedPrompt});
    await h.emit("session_compact", {reason: "threshold", willRetry: false});
    await h.emit("before_agent_start", {messageType: "user", prompt: before.lastInjectedPrompt});
    await h.emit("before_agent_start", {messageType: "user", prompt: "Expanded input"});
    const state = await h.read();
    assert.equal(state.autoResume, true);
    assert.equal(state.pauseReason, "");
    assert.equal(h.notices.length, 0);
    await h.settle();
    assert.equal(h.outgoing.length, 1);
  });
}

test("image-only in-band guidance keeps autoResume armed after normal settle", async t => {
  const h = await harness(t, {prime: false});
  const images = [{type: "image", mimeType: "image/png", data: "synthetic"}];
  await h.emit("input", {source: "interactive", text: "", images});
  await h.emit("before_agent_start", {messageType: "user", prompt: "", images});
  assert.equal((await h.read()).autoResume, true);
  await h.settle();
  assert.equal(h.outgoing.length, 1);
});

test("explicit /loopx pause and /loopx stop persist explicit_pause until /loopx resume", async t => {
  for (const cmd of ["pause", "stop"]) {
    const h = await harness(t);
    const before = await h.read();
    await h.command(cmd);
    const paused = await h.read();
    assert.equal(paused.autoResume, false);
    assert.equal(paused.pauseReason, "explicit_pause");
    assert.equal(paused.generation, before.generation + 1);
    const probes = h.probes();
    await h.settle();
    assert.equal(h.probes(), probes);
    assert.equal(h.outgoing.length, 0);
    await h.restart();
    await h.emit("input", {source: "rpc", text: "Review the sample"});
    await h.settle();
    assert.equal(h.probes(), probes);
    assert.equal((await h.read()).pauseReason, "explicit_pause");
    await h.command("resume");
    assert.equal(h.probes(), probes + 1);
    assert.equal(h.outgoing.shift(), "Synthetic task body");
    const resumed = await h.read();
    h.busy();
    await h.emit("input", {source: "rpc", streamingBehavior: "followUp", text: "Compare the next sample"});
    await h.emit("agent_end", {messages: [{role: "assistant", stopReason: "stop"}]});
    await h.settle();
    assert.equal(h.probes(), probes + 2);
    assert.deepEqual(h.outgoing, ["Synthetic task body"]);
    const current = await h.read();
    assert.equal(current.autoResume, true);
    assert.equal(current.generation, resumed.generation);
    assert.equal(current.pauseReason, "");
  }
});

test("only the final Pi outcome delays another automatic run", async t => {
  const h = await harness(t, {prime: false});
  const timers = [];
  t.mock.method(globalThis, "setTimeout", (callback, ms) => {
    timers.push({callback, ms});
    return {unref() {}};
  });
  await h.emit("agent_before_settle", {outcome: "error"});
  await h.settle();
  assert.equal(h.probes(), 1);
  assert.deepEqual(h.outgoing, []);
  assert.equal(timers.length, 1);
  assert.equal((await h.read()).autoResume, true);
  await timers[0].callback();
  assert.equal(h.probes(), 2);
  assert.deepEqual(h.outgoing, ["Synthetic task body"]);
  // Pi may recover internally before final settlement.
  await h.emit("agent_before_settle", {outcome: "error", continue: true});
  await h.emit("agent_before_settle", {outcome: "completed"});
  await h.settle();
  assert.equal(h.outgoing.length, 2);
  assert.equal(timers.length, 1);
});

test("OAuth auth_expired assistant error pauses durably with auth_expired until /loopx resume", async t => {
  const h = await harness(t);
  await h.emit("agent_end", {
    messages: [{role: "assistant", stopReason: "error", errorMessage: "OAuth token expired (invalid_grant); please re-login"}],
  });
  const paused = await h.read();
  assert.equal(paused.autoResume, false);
  assert.equal(paused.pauseReason, "auth_expired");
  const probes = h.probes();
  await h.settle();
  assert.equal(h.probes(), probes);
  assert.equal(h.outgoing.length, 0);
  await h.command("resume");
  assert.equal(h.probes(), probes + 1);
  assert.equal(h.outgoing.length, 1);
});

test("an input observed after abort preserves the existing pause reason", async t => {
  const h = await harness(t);
  await h.emit("agent_end", {messages: [{role: "assistant", stopReason: "aborted"}]});
  const aborted = await h.read();
  await h.emit("input", {source: "interactive", text: "Inspect the result"});
  await h.emit("before_agent_start", {messageType: "user", prompt: "Inspect the result"});
  assert.equal((await h.read()).pauseReason, "aborted");
  assert.equal((await h.read()).generation, aborted.generation);
});

test("idle resume after a persisted abort dispatches without an agent_settled event", async t => {
  const h = await harness(t);
  await h.emit("agent_end", {messages: [{role: "assistant", stopReason: "aborted"}]});
  await h.restart();
  const probes = h.probes();
  await h.command("resume");
  assert.equal(h.probes(), probes + 1);
  assert.deepEqual(h.outgoing, ["Synthetic task body"]);
  assert.equal((await h.read()).pauseReason, "");
});

test("busy resume waits for agent_settled before dispatching", async t => {
  const h = await harness(t);
  h.busy();
  await h.emit("input", {source: "rpc", text: "Inspect the result"});
  const probes = h.probes();
  await h.command("resume");
  assert.equal(h.probes(), probes);
  assert.equal(h.outgoing.length, 0);
  assert.equal((await h.read()).autoResume, true);
  await h.settle();
  assert.equal(h.probes(), probes + 1);
  assert.deepEqual(h.outgoing, ["Synthetic task body"]);
});

test("explicit /loopx pause during a pending resume survives adapter restart", async t => {
  const h = await harness(t);
  h.busy();
  await h.emit("agent_end", {messages: [{role: "assistant", stopReason: "aborted"}]});
  const before = await h.read();
  assert.equal(before.autoResume, false);
  const entered = Promise.withResolvers(), release = Promise.withResolvers();
  const rename = fs.rename;
  let blocked = false;
  t.mock.method(fs, "rename", async (from, to) => {
    if (!blocked && String(to).startsWith(h.directory + path.sep)) {
      const value = JSON.parse(await fs.readFile(from, "utf8"));
      if (value.autoResume) {
        blocked = true;
        entered.resolve();
        await release.promise;
      }
    }
    return rename(from, to);
  });
  t.after(() => release.resolve());
  const resume = h.command("resume");
  await entered.promise;
  const pause = h.command("pause");
  release.resolve();
  await Promise.all([resume, pause]);
  assert.equal((await h.read()).autoResume, false);
  assert.equal((await h.read()).pauseReason, "explicit_pause");
  for (const restart of [false, true]) {
    if (restart) await h.restart();
    const probes = h.probes(), messages = h.outgoing.length;
    await h.settle();
    assert.equal(h.probes() - probes, 0);
    assert.equal(h.outgoing.length - messages, 0);
  }
  const probes = h.probes(), messages = h.outgoing.length;
  await h.command("resume");
  assert.equal(h.probes() - probes, 1, "later explicit resume obtains fresh admission");
  assert.equal(h.outgoing.length - messages, 1);
});

test("Pi /loopx forwards leading --goal-id to start-goal and rejects missing value", async t => {
  const seen = [];
  const origReply = cliReply;
  t.after(() => { cliReply = origReply; });
  const h = await harness(t, { prime: false });
  cliReply = args => {
    seen.push(args);
    return {
      goal_id: "existing-goal", project: "synthetic-project",
      project_connection: { registry: "synthetic-registry", connection_state: "connected" },
      host_loop_activation: {
        activation_allowed: true, agent_id: "synthetic-agent",
        available_capabilities: ["task_lease_v0"],
      },
    };
  };
  await h.command("--goal-id existing-goal Continue existing goal");
  assert.equal(seen.length, 1);
  const idx = seen[0].indexOf("--goal-id");
  assert.ok(idx !== -1, "expected --goal-id in start-goal argv");
  assert.equal(seen[0][idx + 1], "existing-goal");
  assert.equal(seen[0][seen[0].indexOf("--goal-text") + 1], "Continue existing goal");

  await h.command("--goal-id=other-goal Resume work");
  assert.equal(seen.length, 2);
  assert.equal(seen[1][seen[1].indexOf("--goal-id") + 1], "other-goal");
  assert.equal(seen[1][seen[1].indexOf("--goal-text") + 1], "Resume work");

  await h.command("--goal-id\ttab-goal\nMultiline task");
  assert.equal(seen.length, 3);
  assert.equal(seen[2][seen[2].indexOf("--goal-id") + 1], "tab-goal");
  assert.equal(seen[2][seen[2].indexOf("--goal-text") + 1], "Multiline task");

  await h.command("Fresh goal without flag");
  assert.equal(seen.length, 4);
  assert.equal(seen[3].includes("--goal-id"), false);
  assert.equal(seen[3][seen[3].indexOf("--goal-text") + 1], "Fresh goal without flag");

  await h.command("--goal-id-note Keep literal text");
  assert.equal(seen.length, 5);
  assert.equal(seen[4].includes("--goal-id"), false);
  assert.equal(seen[4][seen[4].indexOf("--goal-text") + 1], "--goal-id-note Keep literal text");

  for (const invalid of ["--goal-id", "--goal-id=", "--goal-id= Continue", "--goal-id --new-peer Continue", "--goal-id existing-goal", "--goal-id=existing-goal"]) {
    const beforeCalls = seen.length;
    h.notices.length = 0;
    await h.command(invalid);
    assert.equal(seen.length, beforeCalls, `${invalid} must not invoke CLI`);
    assert.equal(h.notices.at(-1)?.kind, "error", `${invalid} must notify error`);
  }
});
