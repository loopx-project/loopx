import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import test from "node:test"
import { promises as fs } from "node:fs"
import os from "node:os"
import path from "node:path"

import {
  BRIDGE_SCHEMA_VERSION,
  DEFAULT_RETRY_MINUTES,
  buildTaskLeaseArgs,
  createBindingStore,
  createEphemeralSessionIdentity,
  createGoalLoop,
  createMemoryBindingStore,
  hasAbortedAssistantMessage,
  piThreadId,
  resolveQuotaDecisionEnvelope,
  runPiTaskLease,
  sanitizedKey,
  sessionKey,
  waitPlan,
} from "../loopx/hosts/pi/pi-goal-loop-runtime.mjs"

test("Pi thread identity is private, stable and distinguishes colliding basenames", () => {
  const file = path.join(os.tmpdir(), "project-a", "session.jsonl")
  const id = piThreadId(file)
  assert.equal(id, piThreadId(file))
  assert.notEqual(id, piThreadId(path.join(os.tmpdir(), "project-b", "session.jsonl")))
  assert.notEqual(piThreadId("session?.jsonl"), piThreadId("session*.jsonl"))
  assert.match(id, /^[A-Za-z0-9_-]+$/)
  assert.ok(!id.includes(os.tmpdir()))
  assert.equal(piThreadId(undefined), null)
  assert.equal(piThreadId(""), null)
  assert.equal(piThreadId("  "), null)
  assert.equal(piThreadId(path.join(os.tmpdir(), "sessions") + path.sep), null)
})


test("LOOPX_PI_THREAD_ID override takes precedence over the session file path", () => {
  const original = process.env.LOOPX_PI_THREAD_ID
  try {
    process.env.LOOPX_PI_THREAD_ID = "stable-project-identity"
    const file = path.join(os.tmpdir(), "2026-10-22T10-43-51-124Z_uuid1.jsonl")
    assert.equal(piThreadId(file), "stable-project-identity")
    const file2 = path.join(os.tmpdir(), "2026-10-23T09-12-04-887Z_uuid2.jsonl")
    assert.equal(piThreadId(file2), "stable-project-identity")
  } finally {
    if (original === undefined) {
      delete process.env.LOOPX_PI_THREAD_ID
    } else {
      process.env.LOOPX_PI_THREAD_ID = original
    }
  }
})


test("blank LOOPX_PI_THREAD_ID falls through to session file derivation", () => {
  const original = process.env.LOOPX_PI_THREAD_ID
  try {
    process.env.LOOPX_PI_THREAD_ID = "   "
    const file = path.join(os.tmpdir(), "session.jsonl")
    assert.equal(piThreadId(file), sessionKey(file))
    delete process.env.LOOPX_PI_THREAD_ID
    assert.equal(piThreadId(file), sessionKey(file))
  } finally {
    if (original === undefined) {
      delete process.env.LOOPX_PI_THREAD_ID
    } else {
      process.env.LOOPX_PI_THREAD_ID = original
    }
  }
})


function memoryBindingStore() {
  const bindings = new Map()
  return {
    bindings,
    async read(key) {
      return bindings.get(key) || null
    },
    async write(key, changes, expected) {
      const current = bindings.get(key) || {}
      if (expected) {
        if (
          expected.generation !== undefined &&
          (current.generation || 0) !== expected.generation
        ) {
          return null
        }
        if (expected.goalId !== undefined && (current.goalId || "") !== expected.goalId) {
          return null
        }
        if (expected.autoResume !== undefined && current.autoResume !== expected.autoResume) {
          return null
        }
      }
      const value = {
        schemaVersion: BRIDGE_SCHEMA_VERSION,
        sessionKey: key,
        directory: "/workspace",
        goalId: "",
        agentId: "",
        registryPath: "",
        availableCapabilities: [],
        taskBody: "",
        autoResume: true,
        terminal: false,
        pauseReason: "",
        generation: 0,
        schedulerToken: "",
        unchangedPolls: 0,
        lastInjectedPrompt: "",
        ...current,
        ...changes,
      }
      bindings.set(key, value)
      return value
    },
    async remove(key) {
      bindings.delete(key)
    },
  }
}

function testAuthority(key, goalId) {
  return {
    schemaVersion: "loopx_pi_session_authority_v0",
    token: `host-token-${key}`,
    goalId,
    agentId: "agent-test",
    registryPath: "/workspace/registry.json",
    availableCapabilities: ["task_lease_v0"],
  }
}

async function activateWithAuthority(loop, key, fields) {
  const goalId = String(fields.goalId || `goal-${key}`)
  const authority = testAuthority(key, goalId)
  loop.bindAuthority(key, authority)
  return loop.activate(key, {
    ...fields,
    activationToken: authority.token,
  })
}


function terminalDecision() {
  return {
    should_run: false,
    effective_action: "terminal_no_followup",
    reason: "validated closure",
    goal_frontier_projection: {
      terminal_state: {
        schema_version: "goal_terminal_state_v0",
        kind: "no_followup",
        derived: true,
        source: "validated_goal_closure",
      },
      source_completeness: {
        schema_version: "goal_terminal_source_completeness_v0",
        user_todos: "valid",
        agent_todos: "valid",
      },
    },
  }
}


function backoffDecision() {
  return {
    should_run: false,
    scheduler_hint: {
      action: "backoff_waiting_for_user",
      reset_policy: { reset_token: "wait-1" },
      unchanged_poll: {
        limits: { local_scheduler: 3 },
        after_limits: { local_scheduler: "stop_tick_loop" },
        final_quota_replan_check_enabled: true,
        final_quota_replan_check_action: "rerun_quota_should_run_once",
      },
      cold_path_detail: {
        local_scheduler: {
          recommended_interval_minutes: 3,
          example_progression_minutes: [3, 6, 12],
          unchanged_poll_limit: 3,
          after_limit: "stop_tick_loop",
          final_quota_replan_check: {
            enabled: true,
            action: "rerun_quota_should_run_once",
          },
        },
      },
    },
  }
}


function gatedStore() {
  const inner = memoryBindingStore()
  const writes = []
  let reads = 0
  let gate = null
  let releaseGate = null
  let markPostProbeReadStarted = null
  const postProbeReadStarted = new Promise((resolve) => {
    markPostProbeReadStarted = resolve
  })
  return {
    store: {
      async read(key) {
        reads += 1
        // activate's generation read, settle's pre-check and
        // evaluateIdleOnce's binding read happen before the probe; the fourth
        // read is the post-probe read.
        if (reads === 4) {
          markPostProbeReadStarted()
          if (gate) await gate
        }
        return inner.read(key)
      },
      async write(key, changes) {
        writes.push({ key, changes })
        return inner.write(key, changes)
      },
      async remove(key) {
        return inner.remove(key)
      },
    },
    writes,
    postProbeReadStarted,
    hangPostProbeRead() {
      gate = new Promise((resolve) => {
        releaseGate = resolve
      })
    },
    releasePostProbeRead() {
      if (releaseGate) releaseGate()
    },
  }
}


function harness(initialDecision, workbenchThreadId, hasQueuedInput) {
  const store = memoryBindingStore()
  const calls = { send: 0, quota: 0, notify: 0, messages: [] }
  const scheduled = []
  let decision = initialDecision
  const loop = createGoalLoop({
    hasQueuedInput,
    workbenchThreadId,
    quotaProbe: async () => {
      calls.quota += 1
      const value = typeof decision === "function" ? decision(calls.quota) : decision
      if (value instanceof Error) throw value
      return value
    },
    sendMessage: (prompt) => {
      calls.send += 1
      calls.messages.push(prompt)
    },
    setTimer: (callback, delayMs) => {
      const timer = { callback, cleared: false, delayMs }
      scheduled.push(timer)
      return timer
    },
    clearTimer: (timer) => {
      timer.cleared = true
    },
  })
  const services = {
    store,
    isIdle: () => true,
    notify: () => {
      calls.notify += 1
    },
  }
  const activate = async (key, overrides = {}) =>
    activateWithAuthority(loop, key, {
      goalId: `goal-${key}`,
      taskBody: "LoopX task body",
      autoResume: true,
      terminal: false,
      ...overrides,
    })
  return {
    calls,
    loop,
    scheduled,
    services,
    store,
    activate,
    setDecision(value) {
      decision = value
    },
  }
}


test("run_now injects the heartbeat task body exactly once", async () => {
  const fixture = harness({ should_run: true, scheduler_hint: { action: "run_now" } })
  fixture.loop.bind("session-1", fixture.services)
  await fixture.activate("session-1")
  await fixture.loop.settle("session-1")

  assert.equal(fixture.calls.quota, 1)
  assert.equal(fixture.calls.send, 1)
  assert.equal(fixture.calls.messages[0], "LoopX task body")
  assert.equal(fixture.scheduled.length, 0)
  const binding = await fixture.store.read("session-1")
  assert.equal(binding.lastInjectedPrompt, "LoopX task body")
  assert.equal(binding.autoResume, true)
})

test("Workbench queue takes precedence before and during admission without pausing the goal", async () => {
  for (const duringProbe of [false, true]) {
    let queued = !duringProbe
    const f = harness(n => {
      if (duringProbe && n === 1) queued = true
      return { should_run: true }
    }, "thread", () => queued)
    const key = "session"
    f.loop.bind(key, f.services)
    await f.activate(key)
    await f.loop.settle(key)
    assert.equal(f.calls.send, 0)
    assert.equal(f.calls.quota, Number(duringProbe))
    const waiting = f.scheduled.at(-1)
    await waiting.callback()
    assert.equal(f.calls.quota, Number(duringProbe))
    assert.equal((await f.store.read(key)).autoResume, true)

    // A real delivery invalidates the pending check. A withdrawal has no
    // input event and must still let the goal recheck admission.
    const retry = f.scheduled.at(-1)
    if (duringProbe) await f.loop.ownerInput(key)
    queued = false
    await retry.callback()
    if (duringProbe) {
      assert.equal(f.calls.send, 0)
      await f.loop.settle(key)
    }
    assert.equal(f.calls.send, 1)
    assert.equal(f.calls.quota, Number(duringProbe) + 1)
  }
})

function taskLeaseBinding(overrides = {}) {
  return {
    directory: "project",
    registryPath: "registry.json",
    goalId: "goal-lease",
    agentId: "agent-lease",
    activationToken: "lease-token",
    availableCapabilities: ["task_lease_v0"],
    terminal: false,
    ...overrides,
  }
}

function taskLeaseAuthority(overrides = {}) {
  return {
    schemaVersion: "loopx_pi_session_authority_v0",
    token: "lease-token",
    goalId: "goal-lease",
    agentId: "agent-lease",
    registryPath: "registry.json",
    availableCapabilities: ["task_lease_v0"],
    ...overrides,
  }
}


test("validated terminal no-follow-up stops and notifies without a message", async () => {
  const fixture = harness(terminalDecision())
  fixture.loop.bind("session-terminal", fixture.services)
  await fixture.activate("session-terminal")
  const notifyAfterActivate = fixture.calls.notify
  await fixture.loop.settle("session-terminal")

  assert.equal(fixture.calls.quota, 1)
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.calls.notify, notifyAfterActivate + 1)
  assert.equal(fixture.scheduled.length, 0)
  const binding = await fixture.store.read("session-terminal")
  assert.equal(binding.terminal, true)
  assert.equal(binding.autoResume, false)
})


test("only the owning Workbench thread can recover a scheduled check and Quota still decides", async () => {
  for (const decision of [backoffDecision(), new Error("offline"), { should_run: true }]) {
    const before = harness(decision, "hub-thread")
    const key = "native-session"
    before.loop.bind(key, before.services)
    await before.activate(key)
    await before.loop.settle(key, { failed: decision.should_run === true })
    assert.equal(before.calls.send, 0)
    const previous = await before.store.read(key)
    assert.equal(previous.pendingWake?.threadId, "hub-thread")
    assert.equal(previous.pendingWake.generation, previous.generation)
    before.loop.dispose()
    const restart = harness({ should_run: true, effective_action: "normal_run" }, "hub-thread")
    restart.loop.bind(key, { ...restart.services, store: before.store })
    await restart.loop.restore(key)
    await restart.loop.restore(key)
    assert.equal(restart.scheduled.length, 1)
    assert.ok(restart.scheduled[0].delayMs > 0 && restart.scheduled[0].delayMs <= 180_000)
    assert.equal(restart.calls.quota, 0)
    assert.equal(restart.calls.send, 0)
    await restart.scheduled[0].callback()
    assert.equal(restart.calls.quota, 1)
    assert.equal(restart.calls.send, 1)
    assert.equal((await before.store.read(key)).pendingWake, null)
    restart.loop.dispose()
  }
})

test("restart never re-arms an explicit stop, a missing timer, another owner or a changed generation", async () => {
  const key = "original"
  for (const state of ["foreign", "absent", "paused", "terminal", "replaced", "retarget", "agent", "stop", "latePause", "newer", "guidance"]) {
    const prior = harness(state === "stop" ? { should_run: false } : backoffDecision(), "owner")
    prior.loop.bind(key, prior.services)
    await prior.activate(key)
    await prior.loop.settle(key)
    prior.loop.dispose()
    const store = prior.store
    if (state === "absent") await store.write(key, { pendingWake: null })
    if (state === "paused") await store.write(key, { autoResume: false })
    if (state === "terminal") await store.write(key, { terminal: true })
    if (state === "replaced") await store.write(key, { generation: 90 })
    if (state === "retarget") await store.write(key, { goalId: "replacement" })
    if (state === "agent") await store.write(key, { agentId: "replacement" })
    const fixture = harness({ should_run: true }, state === "foreign" ? "elsewhere" : "owner")
    fixture.loop.bind(key, { ...fixture.services, store })
    await fixture.loop.restore(key)
    if (["latePause", "newer", "guidance"].includes(state)) {
      assert.equal(fixture.scheduled.length, 1)
      if (state === "guidance") {
        await fixture.loop.ownerInput(key)
        assert.equal((await store.read(key)).pendingWake, null)
      }
      else await store.write(key, state === "newer" ? { generation: 91 } : { autoResume: false })
      await fixture.scheduled[0].callback()
    } else assert.equal(fixture.scheduled.length, 0, state)
    assert.equal(fixture.calls.quota, 0)
    assert.equal(fixture.calls.send, 0)
    fixture.loop.dispose()
  }
})

test("failed Pi runs wait, persist one wake and recheck Quota on the same binding", async () => {
  const key = "failed-run"
  const f = harness({ should_run: true }, "hub")
  f.loop.bind(key, f.services)
  await f.activate(key)
  const original = await f.store.read(key)
  for (const minutes of [3, 6, 12, 24, 48, 60, 60]) {
    const before = f.calls.send
    await f.loop.settle(key, { failed: true })
    const timer = f.scheduled.at(-1)
    const current = await f.store.read(key)
    assert.equal(f.calls.send, before)
    assert.equal(current.autoResume, true)
    assert.equal(current.generation, original.generation)
    assert.equal(current.pendingWake.threadId, "hub")
    assert.equal(timer.delayMs, minutes * 60_000)
    const probes = f.calls.quota
    await timer.callback()
    await timer.callback()
    assert.equal(f.calls.quota, probes + 1)
    assert.equal(f.calls.send, before + 1)
    assert.equal((await f.store.read(key)).pendingWake, null)
  }
  // Success clears the streak. A check can revoke permission before a retry.
  await f.loop.settle(key)
  assert.equal(f.calls.send, 8)
  await f.loop.settle(key, { failed: true })
  assert.equal(f.scheduled.at(-1).delayMs, DEFAULT_RETRY_MINUTES * 60_000)
  f.setDecision(terminalDecision())
  await f.scheduled.at(-1).callback()
  assert.equal(f.calls.send, 8)
  assert.equal((await f.store.read(key)).terminal, true)
})

test("a queued owner message can be withdrawn or delivered during failed-run recovery", async () => {
  for (const delivered of [false, true]) {
    let queued = true
    const key = "input-ready"
    const f = harness({ should_run: true }, "hub", () => queued)
    f.loop.bind(key, f.services)
    await f.activate(key)
    await f.loop.settle(key, { failed: true })
    assert.equal(f.calls.quota, 0)
    const pending = f.scheduled.at(-1)
    if (delivered) await f.loop.ownerInput(key)
    queued = false
    await pending.callback()
    assert.equal(f.calls.send, 0)
    if (delivered) {
      assert.equal(f.calls.quota, 0)
      await f.loop.settle(key)
      assert.equal(f.calls.send, 1)
    } else {
      assert.equal(f.calls.quota, 1)
      assert.equal(f.scheduled.at(-1).delayMs, DEFAULT_RETRY_MINUTES * 60_000)
      await f.scheduled.at(-1).callback()
      assert.equal(f.calls.send, 1)
    }
  }
})

test("failure recovery honors a longer Core wait and an explicit stop", async () => {
  const key = "core-delay"
  const wait = backoffDecision()
  const hint = wait.scheduler_hint.cold_path_detail.local_scheduler
  hint.recommended_interval_minutes = 23
  hint.example_progression_minutes = [23]
  const f = harness(wait, "hub")
  f.loop.bind(key, f.services)
  await f.activate(key)
  await f.loop.settle(key, { failed: true })
  assert.equal(f.scheduled.at(-1).delayMs, 23 * 60_000)
  f.setDecision({ should_run: false, scheduler_hint: { action: "stop_until_explicit_resume" } })
  await f.scheduled.at(-1).callback()
  assert.equal((await f.store.read(key)).autoResume, false)
  assert.equal(f.calls.send, 0)
  assert.equal(f.scheduled.length, 1)
})

test("a failed host cannot override stop, or delay a newer user turn", async () => {
  for (const stop of [true, false]) {
    const key = "failure-fence"
    const f = harness(stop ? terminalDecision() : { should_run: true }, "hub")
    f.loop.bind(key, f.services)
    await f.activate(key)
    await f.loop.settle(key, { failed: true })
    if (stop) {
      assert.equal((await f.store.read(key)).terminal, true)
      assert.equal(f.scheduled.length, 0)
    } else {
      const timer = f.scheduled.at(-1)
      await f.loop.ownerInput(key)
      assert.equal(timer.cleared, true)
      assert.equal((await f.store.read(key)).pendingWake, null)
      await f.loop.settle(key)
      await timer.callback()
      assert.equal(f.calls.send, 1)
    }
  }
})

test("an explicit pause cancels failure backoff and resume starts a new streak", async () => {
  const f = harness({ should_run: true }, "hub")
  const key = "paused-retry"
  f.loop.bind(key, f.services)
  await f.activate(key)
  await f.loop.settle(key, { failed: true })
  const stale = f.scheduled.at(-1)
  await f.loop.pause(key)
  assert.equal((await f.store.read(key)).pendingWake, null)
  await stale.callback()
  assert.equal(f.calls.quota, 1)
  assert.equal(f.calls.send, 0)
  await f.loop.resume(key)
  assert.equal(f.calls.send, 1)
  await f.loop.settle(key, { failed: true })
  assert.equal(f.scheduled.at(-1).delayMs, DEFAULT_RETRY_MINUTES * 60_000)
})

test("backoff schedules a timer from the scheduler hint", async () => {
  const fixture = harness(backoffDecision())
  fixture.loop.bind("session-backoff", fixture.services)
  await fixture.activate("session-backoff")
  await fixture.loop.settle("session-backoff")

  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 1)
  assert.equal(fixture.scheduled[0].delayMs, 180_000)
  assert.equal(fixture.scheduled[0].cleared, false)
})


test("fails closed with a bounded retry after a quota probe failure", async () => {
  const fixture = harness(new Error("network timeout"))
  fixture.loop.bind("session-timeout", fixture.services)
  await fixture.activate("session-timeout")
  await fixture.loop.settle("session-timeout")

  assert.equal(fixture.calls.quota, 1)
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 1)
  assert.equal(fixture.scheduled[0].delayMs, DEFAULT_RETRY_MINUTES * 60_000)
  assert.equal(fixture.scheduled[0].cleared, false)
})


test("a user-driven in-band guidance prompt cancels the scheduled timer without disabling auto-resume", async () => {
  const fixture = harness(backoffDecision())
  fixture.loop.bind("session-pause", fixture.services)
  await fixture.activate("session-pause")
  await fixture.loop.settle("session-pause")
  assert.equal(fixture.scheduled.length, 1)

  await fixture.loop.userPrompt("session-pause", "change direction")

  const binding = await fixture.store.read("session-pause")
  assert.equal(binding.autoResume, true)
  assert.equal(binding.pauseReason, "")
  assert.equal(fixture.scheduled[0].cleared, true)

  const probesBefore = fixture.calls.quota
  await fixture.loop.settle("session-pause")
  assert.equal(fixture.calls.quota, probesBefore + 1)
})


test("an aborted Pi run pauses durably and cancels the scheduled timer", async () => {
  const fixture = harness(backoffDecision())
  fixture.loop.bind("session-abort", fixture.services)
  await fixture.activate("session-abort")
  await fixture.loop.settle("session-abort")
  assert.equal(fixture.scheduled.length, 1)

  await fixture.loop.interrupt("session-abort")

  const binding = await fixture.store.read("session-abort")
  assert.equal(binding.autoResume, false)
  assert.equal(binding.pauseReason, "aborted")
  assert.equal(fixture.scheduled[0].cleared, true)

  const probesBefore = fixture.calls.quota
  await fixture.loop.settle("session-abort")
  assert.equal(fixture.calls.quota, probesBefore)

  fixture.setDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await fixture.loop.resume("session-abort")
  assert.equal((await fixture.store.read("session-abort")).pauseReason, "")
  assert.equal(fixture.calls.quota, probesBefore + 1)
  assert.equal(fixture.calls.send, 1)
})


test("agent_end abort detection ignores non-aborted and non-assistant messages", () => {
  assert.equal(hasAbortedAssistantMessage(null), false)
  assert.equal(hasAbortedAssistantMessage([{ role: "assistant", stopReason: "stop" }]), false)
  assert.equal(hasAbortedAssistantMessage([{ role: "user", stopReason: "aborted" }]), false)
  assert.equal(
    hasAbortedAssistantMessage([
      { role: "toolResult", content: [] },
      { role: "assistant", stopReason: "aborted" },
    ]),
    true,
  )
})


test("auto-resume compare-and-swap rejects a continuation write after pause", async () => {
  const store = createMemoryBindingStore()
  await store.write("session-cas-pause", {
    goalId: "goal-cas-pause",
    generation: 1,
    autoResume: true,
  })
  await store.write("session-cas-pause", { autoResume: false })

  const committed = await store.write(
    "session-cas-pause",
    { lastInjectedPrompt: "must-not-send" },
    { generation: 1, goalId: "goal-cas-pause", autoResume: true },
  )

  assert.equal(committed, null)
  assert.equal((await store.read("session-cas-pause")).lastInjectedPrompt, "")
})


test("an injected follow-up prompt keeps auto-resume armed", async () => {
  const fixture = harness({ should_run: true, scheduler_hint: { action: "run_now" } })
  fixture.loop.bind("session-injected", fixture.services)
  await fixture.activate("session-injected")
  await fixture.loop.settle("session-injected")
  assert.equal(fixture.calls.send, 1)

  await fixture.loop.userPrompt("session-injected", "LoopX task body")

  const binding = await fixture.store.read("session-injected")
  assert.equal(binding.autoResume, true)
})


test("no caller flag alters in-band deferral of a foreign prompt", async () => {
  const fixture = harness(backoffDecision())
  fixture.loop.bind("session-foreign-prompt", fixture.services)
  await fixture.activate("session-foreign-prompt")
  await fixture.loop.settle("session-foreign-prompt")
  assert.equal(fixture.scheduled.length, 1)

  await fixture.loop.userPrompt("session-foreign-prompt", "## Goal\n- continue after compaction", {
    hostGenerated: true,
  })

  const binding = await fixture.store.read("session-foreign-prompt")
  assert.equal(binding.autoResume, true)
  assert.equal(binding.pauseReason, "")
  assert.equal(fixture.scheduled[0].cleared, true)
})


test("session_shutdown during an in-flight probe stops the old session", async () => {
  let releaseDecision
  const pendingDecision = new Promise((resolve) => {
    releaseDecision = resolve
  })
  const fixture = harness(pendingDecision)
  fixture.loop.bind("session-shutdown-in-flight", fixture.services)
  await fixture.activate("session-shutdown-in-flight")

  const settled = fixture.loop.settle("session-shutdown-in-flight")
  for (let index = 0; index < 5 && fixture.calls.quota === 0; index += 1) {
    await Promise.resolve()
  }
  assert.equal(fixture.calls.quota, 1)

  // session_shutdown atomically disposes the extension instance.
  fixture.loop.dispose()
  releaseDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await settled

  // The in-flight probe returns to the disposed guard: no old task body is
  // sent and no timer is rescheduled past the boundary.
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 0)
})


test("session_shutdown clears every scheduled timer", async () => {
  const fixture = harness(backoffDecision())
  for (const key of ["session-dispose-a", "session-dispose-b"]) {
    fixture.loop.bind(key, fixture.services)
    await fixture.activate(key)
    await fixture.loop.settle(key)
  }
  assert.equal(fixture.scheduled.length, 2)
  assert.equal(fixture.scheduled.every((timer) => timer.cleared), false)

  fixture.loop.dispose()

  assert.equal(fixture.scheduled.every((timer) => timer.cleared), true)
})


test("user guidance during an in-flight probe defers mid-turn injection while keeping auto-resume armed", async () => {
  let releaseDecision
  const pendingDecision = new Promise((resolve) => {
    releaseDecision = resolve
  })
  const fixture = harness(pendingDecision)
  fixture.loop.bind("session-intervention", fixture.services)
  await fixture.activate("session-intervention")
  const settled = fixture.loop.settle("session-intervention")
  for (let index = 0; index < 5 && fixture.calls.quota === 0; index += 1) {
    await Promise.resolve()
  }
  assert.equal(fixture.calls.quota, 1)

  await fixture.loop.userPrompt("session-intervention", "change direction")
  releaseDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await settled

  assert.equal(fixture.calls.send, 0)
  assert.equal((await fixture.store.read("session-intervention")).autoResume, true)
})


test("owner guidance invalidates a pre-guidance in-flight probe so settle obtains fresh admission", async () => {
  let releaseOldProbe
  const oldProbe = new Promise((resolve) => {
    releaseOldProbe = resolve
  })
  const probeCalls = []
  let resolveFreshCalled
  const freshCalled = new Promise((resolve) => {
    resolveFreshCalled = resolve
  })
  const fixture = harness(null)
  const store = fixture.store
  const calls = fixture.calls
  let freshProbeResolver
  const loop = createGoalLoop({
    quotaProbe: async (binding) => {
      calls.quota += 1
      probeCalls.push(calls.quota)
      if (calls.quota === 1) return oldProbe
      resolveFreshCalled()
      return new Promise((resolve) => {
        freshProbeResolver = resolve
      })
    },
    sendPrompt: async (prompt) => {
      calls.send += 1
      calls.prompts.push(prompt)
    },
    setTimer: fixture.setTimer,
    clearTimer: fixture.clearTimer,
  })
  loop.bind("session-stale-guidance-probe", fixture.services)
  await activateWithAuthority(loop, "session-stale-guidance-probe", {
    goalId: "goal-stale-guidance",
    taskBody: "LoopX task body",
  })

  // Start pre-guidance evaluation whose quota probe remains pending.
  const preGuidanceSettle = loop.settle("session-stale-guidance-probe")
  for (let index = 0; index < 5 && calls.quota === 0; index += 1) {
    await Promise.resolve()
  }
  assert.equal(calls.quota, 1)

  // Owner sends in-band guidance and the guidance turn settles BEFORE the old probe resolves.
  await loop.ownerInput("session-stale-guidance-probe")
  const postGuidanceSettle = loop.settle("session-stale-guidance-probe")
  await freshCalled
  assert.equal(calls.quota, 2, "settle after owner guidance must obtain fresh admission instead of coalescing")

  // Stale pre-guidance probe returns run_now AFTER settle lifted guidanceFence: must be ignored!
  releaseOldProbe({ should_run: true, scheduler_hint: { action: "run_now" } })
  await preGuidanceSettle
  assert.equal(calls.send, 0, "stale pre-guidance run_now must never dispatch after guidance settles")

  // Fresh post-guidance probe returns Core pause: must be honored.
  freshProbeResolver({
    should_run: false,
    scheduler_hint: { action: "stop_until_explicit_resume", reason: "core_paused" },
  })
  await postGuidanceSettle

  assert.equal(calls.quota, 2)
  assert.equal(calls.send, 0)
  assert.equal((await store.read("session-stale-guidance-probe")).autoResume, false)
})


test("abort during an in-flight probe fences the pending continuation", async () => {
  let releaseDecision
  const pendingDecision = new Promise((resolve) => {
    releaseDecision = resolve
  })
  const fixture = harness(pendingDecision)
  fixture.loop.bind("session-abort-race", fixture.services)
  await fixture.activate("session-abort-race")
  const settled = fixture.loop.settle("session-abort-race")
  for (let index = 0; index < 5 && fixture.calls.quota === 0; index += 1) {
    await Promise.resolve()
  }
  assert.equal(fixture.calls.quota, 1)

  await fixture.loop.interrupt("session-abort-race")
  releaseDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await settled

  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 0)
  assert.equal((await fixture.store.read("session-abort-race")).autoResume, false)
})


test("coalesces concurrent settles into one quota decision", async () => {
  let releaseDecision
  const pendingDecision = new Promise((resolve) => {
    releaseDecision = resolve
  })
  const fixture = harness(pendingDecision)
  fixture.loop.bind("session-coalesced", fixture.services)
  await fixture.activate("session-coalesced")
  const first = fixture.loop.settle("session-coalesced")
  const second = fixture.loop.settle("session-coalesced")
  releaseDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await Promise.all([first, second])

  assert.equal(fixture.calls.quota, 1)
  assert.equal(fixture.calls.send, 1)
})


test("a replaced or consumed timer cannot trigger a stale in-memory Quota check", async () => {
  for (const mode of ["other-thread", "later-wake", "cleared"]) {
    const f = harness(backoffDecision(), "hub")
    const key = "original"
    f.loop.bind(key, f.services)
    await f.activate(key)
    await f.loop.settle(key)
    const {pendingWake} = await f.store.read(key)
    const replacement = mode === "cleared" ? null : mode === "other-thread"
      ? { ...pendingWake, threadId: "another" } : { ...pendingWake, dueAt: pendingWake.dueAt + 1000 }
    await f.store.write(key, {pendingWake: replacement})
    f.setDecision({ok: true, should_run: true})
    await f.scheduled.at(-1).callback()
    assert.equal(f.calls.quota, 1, mode)
    assert.equal(f.calls.send, 0, mode)
    assert.deepEqual((await f.store.read(key)).pendingWake, replacement)
    f.loop.dispose()
  }
})

test("a precise Quota recheck caps coarse Pi backoff without overruling stop or cadence", () => {
  const binding = { schedulerToken: "wait-1", unchangedPolls: 1 }
  const decision = backoffDecision()
  const detail = decision.scheduler_hint.cold_path_detail
  detail.local_scheduler.recheck_after_seconds = 90
  assert.equal(waitPlan(decision, binding).minutes, 1.5)
  delete detail.local_scheduler.recheck_after_seconds
  detail.frontier_recheck = { frontier_recheck_after_seconds: 40 }
  assert.equal(waitPlan(decision, binding).minutes, 1)
  assert.equal(waitPlan(decision, { ...binding, unchangedPolls: 2 }).stop, true)
  for (const invalid of [0, -1, "20", true, Infinity, 1000]) {
    detail.frontier_recheck.frontier_recheck_after_seconds = invalid
    assert.equal(waitPlan(decision, binding).minutes, 6)
  }
})

test("wait plan marks the third unchanged poll for a final check", () => {
  const binding = {
    schedulerToken: "wait-1",
    unchangedPolls: 2,
  }
  const plan = waitPlan(backoffDecision(), binding)
  assert.equal(plan.stop, true)
  assert.equal(plan.finalCheck, true)
  assert.equal(plan.minutes, DEFAULT_RETRY_MINUTES)
})


test("wait plan advances the progression while under the limit", () => {
  const binding = {
    schedulerToken: "wait-1",
    unchangedPolls: 1,
  }
  const plan = waitPlan(backoffDecision(), binding)
  assert.equal(plan.stop, false)
  assert.equal(plan.unchangedPolls, 2)
  assert.equal(plan.minutes, 6)
})


test("wait plan resets the unchanged count when the scheduler token changes", () => {
  const binding = {
    schedulerToken: "stale-token",
    unchangedPolls: 2,
  }
  const plan = waitPlan(backoffDecision(), binding)
  assert.equal(plan.stop, false)
  assert.equal(plan.unchangedPolls, 1)
  assert.equal(plan.minutes, 3)
})


test("third unchanged poll stops only after an unchanged final quota probe", async () => {
  const fixture = harness(backoffDecision())
  const key = "session-final-probe-stop"
  fixture.loop.bind(key, fixture.services)
  await fixture.activate(key)
  await fixture.store.write(key, {
    schedulerToken: "wait-1",
    unchangedPolls: 2,
  })

  await fixture.loop.settle(key)

  assert.equal(fixture.calls.quota, 2)
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 0)
})


test("final quota probe follows a changed run-now decision", async () => {
  const runNow = {
    should_run: true,
    effective_action: "normal_run",
    scheduler_hint: {
      action: "run_now",
      cadence_class: "active_work",
      reset_policy: { reset_token: "run-2" },
    },
  }
  const fixture = harness((probeNumber) =>
    probeNumber === 1 ? backoffDecision() : runNow)
  const key = "session-final-probe-run-now"
  fixture.loop.bind(key, fixture.services)
  await fixture.activate(key)
  await fixture.store.write(key, {
    schedulerToken: "wait-1",
    unchangedPolls: 2,
  })

  await fixture.loop.settle(key)

  assert.equal(fixture.calls.quota, 2)
  assert.equal(fixture.calls.send, 1)
  assert.equal(fixture.scheduled.length, 0)
})


test("failed final quota probe schedules a bounded retry", async () => {
  const fixture = harness((probeNumber) =>
    probeNumber === 2 ? new Error("final probe failed") : backoffDecision())
  const key = "session-final-probe-retry"
  fixture.loop.bind(key, fixture.services)
  await fixture.activate(key)
  await fixture.store.write(key, {
    schedulerToken: "wait-1",
    unchangedPolls: 2,
  })

  await fixture.loop.settle(key)

  assert.equal(fixture.calls.quota, 2)
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 1)
  assert.equal(fixture.scheduled[0].delayMs, DEFAULT_RETRY_MINUTES * 60_000)
})


test("binding store round-trips through the filesystem and retires cleanly", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-goal-loop-store-"))
  try {
    const store = createBindingStore(root)
    const key = sanitizedKey("session / weird*name")

    assert.equal(await store.read(key), null)
    const written = await store.write(key, { goalId: "goal-store", taskBody: "body" })
    assert.equal(written.schemaVersion, BRIDGE_SCHEMA_VERSION)
    assert.equal(written.sessionKey, key)
    assert.equal(written.goalId, "goal-store")
    assert.equal(written.autoResume, true)

    const read = await store.read(key)
    assert.equal(read.taskBody, "body")
    assert.equal(read.directory, root)

    await store.remove(key)
    assert.equal(await store.read(key), null)
    await store.remove(key)
  } finally {
    await fs.rm(root, { recursive: true, force: true })
  }
})


test("an abort pause survives runtime replacement for a persistent session", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-goal-loop-abort-"))
  try {
    const store = createBindingStore(root)
    const first = harness({ should_run: true, scheduler_hint: { action: "run_now" } })
    first.loop.bind("session-persisted-abort", {
      ...first.services,
      store,
    })
    await activateWithAuthority(first.loop, "session-persisted-abort", {
      goalId: "goal-persisted-abort",
      taskBody: "persisted body",
    })
    await first.loop.interrupt("session-persisted-abort")
    first.loop.dispose()

    const second = harness({ should_run: true, scheduler_hint: { action: "run_now" } })
    second.loop.bind("session-persisted-abort", {
      ...second.services,
      store,
    })
    await second.loop.settle("session-persisted-abort")

    assert.equal(second.calls.quota, 0)
    assert.equal(second.calls.send, 0)
    assert.equal((await store.read("session-persisted-abort")).autoResume, false)
  } finally {
    await fs.rm(root, { recursive: true, force: true })
  }
})


test("dispose during the post-probe read stops all side effects when it returns", async () => {
  const gated = gatedStore()
  const calls = { send: 0, quota: 0, notify: 0 }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return { should_run: true, scheduler_hint: { action: "run_now" } }
    },
    sendMessage: () => {
      calls.send += 1
    },
    setTimer: (callback, delayMs) => {
      const timer = { callback, cleared: false, delayMs }
      scheduled.push(timer)
      return timer
    },
    clearTimer: (timer) => {
      timer.cleared = true
    },
  })
  loop.bind("session-race", {
    store: gated.store,
    isIdle: () => true,
    notify: () => {
      calls.notify += 1
    },
  })
  await activateWithAuthority(loop, "session-race", { goalId: "goal-race", taskBody: "old body" })
  const writesBefore = gated.writes.length
  assert.equal(calls.notify, 1) // only the activation notification

  // quota has already returned; the post-probe read is suspended.
  gated.hangPostProbeRead()
  const settled = loop.settle("session-race")
  await gated.postProbeReadStarted
  assert.equal(calls.quota, 1)

  // session_shutdown fires while the post-probe read is still pending.
  loop.dispose()
  gated.releasePostProbeRead()
  await settled

  // The evaluation returns to the epoch guard: no write, no notify, no
  // message, and no timer scheduled past the boundary.
  assert.equal(gated.writes.length, writesBefore)
  assert.equal(calls.notify, 1)
  assert.equal(calls.send, 0)
  assert.equal(scheduled.length, 0)
})


test("ephemeral session identities are unique per extension instance", () => {
  const first = createEphemeralSessionIdentity()
  const second = createEphemeralSessionIdentity()
  assert.notEqual(first.key, second.key)
  assert.notEqual(first.store, second.store)
  assert.match(first.key, /^ephemeral-/)
})


test("ephemeral sessions never inherit the previous run's binding", async () => {
  // Run 1: an ephemeral pi --no-session process binds old-goal into its own
  // in-memory identity.
  const run1 = harness(backoffDecision())
  const identity1 = createEphemeralSessionIdentity()
  run1.loop.bind(identity1.key, {
    store: identity1.store,
    isIdle: () => true,
    notify: () => {},
  })
  await activateWithAuthority(run1.loop, identity1.key, { goalId: "old-goal", taskBody: "old body" })

  // Run 2: a fresh ephemeral process must start empty — no quota probe, no
  // continuation of old-goal, no visible binding — and must activate again.
  const run2 = harness(backoffDecision())
  const identity2 = createEphemeralSessionIdentity()
  run2.loop.bind(identity2.key, {
    store: identity2.store,
    isIdle: () => true,
    notify: () => {},
  })
  await run2.loop.settle(identity2.key)
  assert.equal(run2.calls.quota, 0)
  assert.equal(run2.calls.send, 0)
  assert.equal(await identity2.store.read(identity2.key), null)
})


test("activation during a stale run_now branch prevents stale writes and messages", async () => {
  // Gated store: the first post-activation write (schedulerToken) blocks
  // instead of returning immediately, giving activate() a chance to advance
  // the per-key generation before the old evaluation continues.
  let releaseWrite
  const gate = new Promise((resolve) => {
    releaseWrite = resolve
  })
  const inner = createMemoryBindingStore()
  let writeCalls = 0
  let markWriteBlocked
  const writeBlockedPromise = new Promise((resolve) => {
    markWriteBlocked = resolve
  })
  const gatedStore = {
    async read(key) {
      return inner.read(key)
    },
    async write(key, changes, expected) {
      const index = writeCalls++
      if (index === 1) {
        markWriteBlocked()
        await gate
      }
      return inner.write(key, changes, expected)
    },
    async remove(key) {
      return inner.remove(key)
    },
  }

  const calls = { send: 0, quota: 0, notify: 0, messages: [] }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return { should_run: true, scheduler_hint: { action: "run_now" } }
    },
    sendMessage: (msg) => {
      calls.send += 1
      calls.messages.push(msg)
    },
    setTimer: (cb, ms) => {
      const t = { cb, cleared: false, delayMs: ms }
      scheduled.push(t)
      return t
    },
    clearTimer: (t) => {
      t.cleared = true
    },
  })
  loop.bind("session-race", {
    store: gatedStore,
    isIdle: () => true,
    notify: () => {
      calls.notify++
    },
  })

  // Activate old goal (write #0, generation -> 1).
  await activateWithAuthority(loop, "session-race", { goalId: "old-goal", taskBody: "old-body" })
  assert.equal(calls.notify, 1)

  // Start settle; the probe returns run_now and the scheduler write blocks.
  // Wait for the write to start (so activate cannot preempt it).
  const settled = loop.settle("session-race")
  await writeBlockedPromise
  assert.equal(calls.quota, 1)

  // Now the old evaluation's first branch write is in-flight.  Activate a
  // new goal for the same key — this bumps the per-key generation.
  await activateWithAuthority(loop, "session-race", { goalId: "old-goal", taskBody: "new-body" })
  assert.equal(calls.notify, 2)

  // Release the old write and let the evaluation continue.
  releaseWrite()
  await settled

  // The stale evaluation must not write lastInjectedPrompt or send the old
  // task body after the generation moved.
  assert.equal(calls.send, 0)
  const binding = await inner.read("session-race")
  assert.equal(binding.goalId, "old-goal")
  assert.notEqual(binding.lastInjectedPrompt, "old-body")
})


test("activation during a stale terminal write cannot stop the new goal", async () => {
  // The old goal's terminal commit is blocked mid-flight; the same session
  // activates a new goal, then the stale write is released. The store's
  // compare-and-swap must reject the terminal commit so the new binding is
  // not permanently stopped and no stale terminal notification is sent.
  let releaseWrite
  const gate = new Promise((resolve) => {
    releaseWrite = resolve
  })
  const inner = createMemoryBindingStore()
  let writeCalls = 0
  let markWriteBlocked
  const writeBlockedPromise = new Promise((resolve) => {
    markWriteBlocked = resolve
  })
  const gatedStore = {
    async read(key) {
      return inner.read(key)
    },
    async write(key, changes, expected) {
      const index = writeCalls++
      if (index === 1) {
        markWriteBlocked()
        await gate
      }
      return inner.write(key, changes, expected)
    },
    async remove(key) {
      return inner.remove(key)
    },
  }

  const calls = { send: 0, quota: 0, notify: 0 }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return terminalDecision()
    },
    sendMessage: () => {
      calls.send += 1
    },
    setTimer: (cb, ms) => {
      const t = { cb, cleared: false, delayMs: ms }
      scheduled.push(t)
      return t
    },
    clearTimer: (t) => {
      t.cleared = true
    },
  })
  loop.bind("session-terminal-race", {
    store: gatedStore,
    isIdle: () => true,
    notify: () => {
      calls.notify++
    },
  })

  await activateWithAuthority(loop, "session-terminal-race", {
    goalId: "old-goal",
    taskBody: "old-body",
  })
  const notifyAfterActivate = calls.notify
  assert.equal(notifyAfterActivate, 1)

  const settled = loop.settle("session-terminal-race")
  await writeBlockedPromise
  assert.equal(calls.quota, 1)

  // Re-activate the same session with a new goal while the terminal commit
  // is still in-flight.
  await activateWithAuthority(loop, "session-terminal-race", {
    goalId: "old-goal",
    taskBody: "new-body",
  })
  assert.equal(calls.notify, notifyAfterActivate + 1)

  releaseWrite()
  await settled

  // The stale terminal commit was rejected: the new goal stays alive, no
  // extra notification is emitted, and no message or timer appears.
  assert.equal(calls.notify, notifyAfterActivate + 1)
  assert.equal(calls.send, 0)
  assert.equal(scheduled.length, 0)
  const binding = await inner.read("session-terminal-race")
  assert.equal(binding.goalId, "old-goal")
  assert.equal(binding.terminal, false)
  assert.equal(binding.autoResume, true)
})


test("activation during a stale wait write prevents a stale timer", async () => {
  let releaseWrite
  const gate = new Promise((resolve) => {
    releaseWrite = resolve
  })
  const inner = createMemoryBindingStore()
  let writeCalls = 0
  let markWriteBlocked
  const writeBlockedPromise = new Promise((resolve) => {
    markWriteBlocked = resolve
  })
  const gatedStore = {
    async read(key) {
      return inner.read(key)
    },
    async write(key, changes, expected) {
      const index = writeCalls++
      if (index === 1) {
        markWriteBlocked()
        await gate
      }
      return inner.write(key, changes, expected)
    },
    async remove(key) {
      return inner.remove(key)
    },
  }

  const calls = { send: 0, quota: 0, notify: 0 }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return backoffDecision()
    },
    sendMessage: () => {
      calls.send += 1
    },
    setTimer: (cb, ms) => {
      const t = { cb, cleared: false, delayMs: ms }
      scheduled.push(t)
      return t
    },
    clearTimer: (t) => {
      t.cleared = true
    },
  })
  loop.bind("session-wait-race", {
    store: gatedStore,
    isIdle: () => true,
    notify: () => {
      calls.notify++
    },
  })

  await activateWithAuthority(loop, "session-wait-race", {
    goalId: "old-goal",
    taskBody: "old-body",
  })

  const settled = loop.settle("session-wait-race")
  await writeBlockedPromise
  assert.equal(calls.quota, 1)

  await activateWithAuthority(loop, "session-wait-race", {
    goalId: "old-goal",
    taskBody: "new-body",
  })

  releaseWrite()
  await settled

  // The stale wait commit was rejected: no backoff timer is scheduled for
  // the old goal and the new binding keeps its identity.
  assert.equal(scheduled.length, 0)
  assert.equal(calls.send, 0)
  const binding = await inner.read("session-wait-race")
  assert.equal(binding.goalId, "old-goal")
})


test("file-backed store keeps two long-prefix session keys isolated", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-goal-loop-key-"))
  try {
    const store = createBindingStore(root)
    // Both session files share a >160-char basename prefix and differ only
    // after the old truncation point; the digest must keep the keys apart.
    const shared = "/" + "p".repeat(200) + "/"
    const baseA = "s".repeat(170) + "a"
    const baseB = "s".repeat(170) + "b"
    const keyA = sessionKey(shared + baseA + ".json")
    const keyB = sessionKey(shared + baseB + ".json")
    assert.notEqual(keyA, keyB)

    // The digest suffix must survive filename sanitization, so each key gets
    // its own target file and the bindings never shadow each other.
    await store.write(keyA, { goalId: "goal-a", taskBody: "body-a" })
    assert.equal((await store.read(keyA)).goalId, "goal-a")

    await store.write(keyB, { goalId: "goal-b", taskBody: "body-b" })
    assert.equal((await store.read(keyA)).goalId, "goal-a")
    assert.equal((await store.read(keyB)).goalId, "goal-b")

    // Bidirectional round-trip: removing A leaves B untouched.
    await store.remove(keyA)
    assert.equal(await store.read(keyA), null)
    assert.equal((await store.read(keyB)).goalId, "goal-b")
  } finally {
    await fs.rm(root, { recursive: true, force: true })
  }
})


test("a fresh timer installed during a probe cannot be consumed by the previous evaluation", async () => {
  const key = "thread-1"
  const f = harness(backoffDecision(), "hub")
  const store = createMemoryBindingStore()
  f.loop.bind(key, { ...f.services, store })
  await f.activate(key)
  await f.loop.settle(key)
  const { pendingWake } = await store.read(key)
  const replacement = { ...pendingWake, dueAt: pendingWake.dueAt + 5000 }
  f.setDecision(async () => {
    await store.write(key, { pendingWake: replacement })
    return { should_run: true, effective_action: "normal_run" }
  })
  await f.scheduled[0].callback()
  assert.equal(f.calls.send, 0)
  assert.deepEqual((await store.read(key)).pendingWake, replacement)
  await store.write(key, { pendingWake: { ...replacement, threadId: "other" } })
  await f.loop.settle(key)
  assert.equal(f.calls.quota, 2)
  assert.equal((await store.read(key)).pendingWake?.threadId, "other")
  f.loop.dispose()
})


for (const restart of [false, true]) {
  test(`after consuming a ${restart ? "restored" : "live"} timer, retry a failed wait checkpoint once`, async () => {
    for (const action of ["retry", "pause", "replaced", "generation", "restart"]) {
      const key = "session"
      const store = createMemoryBindingStore()
      const first = harness(backoffDecision(), "hub")
      first.loop.bind(key, { ...first.services, store })
      await first.activate(key)
      await first.loop.settle(key)
      const current = restart ? harness(backoffDecision(), "hub") : first
      if (restart) first.loop.dispose()
      let failed = false
      current.loop.bind(key, {
        ...current.services,
        store: {
          read: (k) => store.read(k),
          write(k, changes, expected) {
            if (!failed && changes.pendingWake && "schedulerToken" in changes) {
              failed = true
              throw new Error("transient wait error")
            }
            return store.write(k, changes, expected)
          },
        },
      })
      if (restart) await current.loop.restore(key)
      await current.scheduled[0].callback()
      assert.ok(failed)
      const retry = await store.read(key)
      assert.ok(retry.pendingWake, action)
      assert.equal(current.scheduled.length, 2)
      const wake = current.scheduled[1]
      if (action === "pause") await current.loop.pause(key)
      if (action === "replaced") {
        await store.write(key, { pendingWake: { ...retry.pendingWake, dueAt: retry.pendingWake.dueAt + 1 } })
      }
      if (action === "generation") await store.write(key, { generation: retry.generation + 1 })
      const resume = action === "restart" ? harness(null, "hub") : current
      if (resume !== current) {
        current.loop.dispose()
        resume.loop.bind(key, { ...resume.services, store })
        await resume.loop.restore(key)
      }
      resume.setDecision({ should_run: true, effective_action: "normal_run" })
      const timer = resume !== current ? resume.scheduled[0] : wake
      await timer.callback()
      await timer.callback()
      const calls = [...new Set([first, current, resume])].map(f => f.calls)
      const allowed = ["retry", "restart"].includes(action)
      assert.equal(calls.reduce((n, c) => n + c.quota, 0), allowed ? 3 : 2, action)
      assert.equal(calls.reduce((n, c) => n + c.send, 0), allowed ? 1 : 0, action)
      resume.loop.dispose()
    }
  })
}


for (const failure of ["read", "after-consume", "replacement"]) {
  test(`a scheduled check retries a transient store failure without admitting a replacement (${failure})`, async () => {
    const key = "session"
    const f = harness(backoffDecision(), "hub-thread")
    const store = createMemoryBindingStore()
    let fault
    f.loop.bind(key, {
      ...f.services,
      store: {
        read(k) {
          if (fault === "read") {
            fault = null
            throw new Error("unavailable binding")
          }
          return store.read(k)
        },
        write(k, changes, expected) {
          if (fault && (changes.lastInjectedPrompt || changes.pendingWake)) {
            throw new Error("unavailable write")
          }
          return store.write(k, changes, expected)
        },
      },
    })
    await f.activate(key)
    await f.loop.settle(key)
    const wake = (await store.read(key)).pendingWake
    fault = failure
    f.setDecision({should_run: true, effective_action: "normal_run"})
    await f.scheduled[0].callback()
    assert.equal(f.calls.send, 0)
    assert.equal(f.scheduled.length, 2)
    if (failure !== "read") assert.equal((await store.read(key)).pendingWake, null)
    fault = null
    if (failure === "replacement") {
      await store.write(key, {pendingWake: {...wake, dueAt: wake.dueAt + 3000}})
    }
    const probes = f.calls.quota
    await f.scheduled[1].callback()
    assert.equal(f.calls.quota - probes, failure === "replacement" ? 0 : 1)
    assert.equal(f.calls.send, failure === "replacement" ? 0 : 1)
    f.loop.dispose()
  })
}


test("store write failure fails closed with a bounded retry", async () => {
  const inner = createMemoryBindingStore()
  let writeCalls = 0
  const throwStore = {
    async read(key) {
      return inner.read(key)
    },
    async write(key, changes, expected) {
      // Throw on the first evaluation write (activate's write is index 0).
      if (writeCalls++ === 1) throw new Error("disk full")
      return inner.write(key, changes, expected)
    },
    async remove(key) {
      return inner.remove(key)
    },
  }
  const calls = { send: 0, quota: 0, notify: 0 }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return { should_run: true, scheduler_hint: { action: "run_now" } }
    },
    sendMessage: () => {
      calls.send += 1
    },
    setTimer: (cb, ms) => {
      const t = { cb, cleared: false, delayMs: ms }
      scheduled.push(t)
      return t
    },
    clearTimer: (t) => {
      t.cleared = true
    },
  })
  loop.bind("session-throw", {
    store: throwStore,
    isIdle: () => true,
    notify: () => {
      calls.notify++
    },
  })

  // activate writes (index 0) — succeeds.
  await activateWithAuthority(loop, "session-throw", { goalId: "goal-throw", taskBody: "body" })

  // settle must not throw; the evaluation catches the store write failure
  // and reschedules instead of propagating.
  await loop.settle("session-throw")

  assert.equal(calls.send, 0)
  assert.ok(scheduled.length > 0, "store write failure must schedule a retry")
})


test("session key stays under the filename sanitization limit", () => {
  const longPath = "/" + "x".repeat(300) + "/" + "y".repeat(300) + ".json"
  const key = sessionKey(longPath)
  assert.ok(key.length < 160)
  assert.match(key, /-[0-9a-f]{16}$/)
})


test("session keys use a collision-resistant digest of the full path", () => {
  const a = sessionKey("/long/common/prefix/session-a.json")
  const b = sessionKey("/long/common/prefix/session-b.json")
  assert.notEqual(a, b)
  assert.match(a, /-/)
  assert.match(b, /-/)
})


test("session keys do not collide on long common prefixes", () => {
  const prefix = "/" + "x".repeat(200) + "/session"
  const a = sessionKey(prefix + "-a.json")
  const b = sessionKey(prefix + "-b.json")
  // Basename labels may be identical after sanitization; the digest
  // distinguishes them.
  assert.notEqual(a, b)
})


test("different session keys never read each other's bindings", async () => {
  const keyA = sessionKey("/workspace/.pi/sessions/session-a.json")
  const keyB = sessionKey("/workspace/.pi/sessions/session-b.json")
  const store = createMemoryBindingStore()
  await store.write(keyA, { goalId: "goal-a", taskBody: "body-a" })
  assert.equal(await store.read(keyB), null)
})


test("memory binding store never shares state across instances", async () => {
  const store = createMemoryBindingStore()
  const key = "ephemeral-session"
  assert.equal(await store.read(key), null)
  await store.write(key, { goalId: "goal-memory" })
  assert.equal((await store.read(key)).goalId, "goal-memory")

  const fresh = createMemoryBindingStore()
  assert.equal(await fresh.read(key), null)

  await store.remove(key)
  assert.equal(await store.read(key), null)
})


test("sanitized key is stable and bounded", () => {
  assert.equal(sanitizedKey("simple"), "simple")
  assert.equal(sanitizedKey(null), "session")
  assert.equal(sanitizedKey("a/b:c d"), "a_b_c_d")
  assert.equal(sanitizedKey("x".repeat(400)).length, 160)
})

test("stale userPrompt write after re-activate cannot pause new goal", async () => {
  // The old goal's userPrompt write is blocked mid-flight; the same session
  // activates a new goal and completes a settle cycle, which creates a new
  // timer. When the old userPrompt write is released, the store's CAS must
  // reject the stale autoResume=false commit so the new binding stays alive
  // and its timer is not cancelled.
  let releaseWrite
  const gate = new Promise((resolve) => {
    releaseWrite = resolve
  })
  const inner = createMemoryBindingStore()
  let writeCalls = 0
  let markWriteBlocked
  const writeBlockedPromise = new Promise((resolve) => {
    markWriteBlocked = resolve
  })
  const gatedStore = {
    async read(key) {
      return inner.read(key)
    },
    async write(key, changes, expected) {
      const index = writeCalls++
      if (index === 1) {
        markWriteBlocked()
        await gate
      }
      return inner.write(key, changes, expected)
    },
    async remove(key) {
      return inner.remove(key)
    },
  }

  const calls = { quota: 0, send: 0, notify: 0 }
  const scheduled = []
  const loop = createGoalLoop({
    quotaProbe: async () => {
      calls.quota += 1
      return runNowDecision("new-body")
    },
    sendMessage: () => {
      calls.send += 1
    },
    setTimer: (cb, ms) => {
      const t = { cb, cleared: false, delayMs: ms }
      scheduled.push(t)
      return t
    },
    clearTimer: (t) => {
      t.cleared = true
    },
  })
  loop.bind("session-user-prompt-race", {
    store: gatedStore,
    isIdle: () => true,
    notify: () => {
      calls.notify++
    },
  })

  await activateWithAuthority(loop, "session-user-prompt-race", {
    goalId: "old-goal",
    taskBody: "old-body",
  })
  assert.equal(calls.notify, 1)

  // explicit pause enters; after reading the old binding, its CAS write is
  // blocked before committing autoResume=false.
  const promptPromise = loop.pause("session-user-prompt-race", "explicit_pause")
  await writeBlockedPromise

  // Re-activate the same session with a new goal while the old userPrompt
  // write is still in-flight, then settle to create a new timer.
  await activateWithAuthority(loop, "session-user-prompt-race", {
    goalId: "old-goal",
    taskBody: "new-body",
  })
  assert.equal(calls.notify, 2)
  const settled = loop.settle("session-user-prompt-race")
  await settled
  assert.equal(calls.quota, 1)
  const activeTimers = scheduled.filter((t) => !t.cleared).length
  assert.equal(activeTimers, 1)

  releaseWrite()
  await promptPromise

  // The stale userPrompt commit was rejected: the new goal stays alive
  // with autoResume=true, no timer was cancelled, and no stale state leaked.
  const binding = await inner.read("session-user-prompt-race")
  assert.equal(binding.goalId, "old-goal")
  assert.equal(binding.autoResume, true)
  assert.equal(scheduled.filter((t) => !t.cleared).length, 1)
})


test("task-lease argv encodes all lifecycle actions with exact flags", () => {
  const binding = taskLeaseBinding()
  const prefix = ["--registry", "registry.json", "--format", "json", "task-lease"]
  const cases = [
    [
      {
        action: "acquire",
        todoId: "todo_alpha",
        idempotencyKey: "turn-1",
        ttlSeconds: 90,
        expectedVersion: 4,
        writeScopes: ["loopx/**", "docs/**"],
      },
      [
        "acquire", "--goal-id", "goal-lease", "--todo-id", "todo_alpha", "--owner", "agent-lease",
        "--idempotency-key", "turn-1", "--ttl-seconds", "90", "--expected-version", "4",
        "--write-scope", "loopx/**", "--write-scope", "docs/**",
      ],
    ],
    [
      {
        action: "renew",
        todoId: "todo_alpha",
        idempotencyKey: "turn-1",
        ttlSeconds: 120,
        expectedVersion: 5,
      },
      [
        "renew", "--goal-id", "goal-lease", "--todo-id", "todo_alpha", "--owner", "agent-lease",
        "--idempotency-key", "turn-1", "--ttl-seconds", "120", "--expected-version", "5",
      ],
    ],
    [
      {
        action: "transfer",
        todoId: "todo_alpha",
        idempotencyKey: "turn-1",
        newOwner: "agent-next",
        newIdempotencyKey: "turn-2",
        ttlSeconds: 180,
        expectedVersion: 6,
      },
      [
        "transfer", "--goal-id", "goal-lease", "--todo-id", "todo_alpha", "--owner", "agent-lease",
        "--idempotency-key", "turn-1", "--new-owner", "agent-next", "--new-idempotency-key", "turn-2",
        "--ttl-seconds", "180", "--expected-version", "6",
      ],
    ],
    [
      { action: "release", todoId: "todo_alpha", idempotencyKey: "turn-1", expectedVersion: 7 },
      [
        "release", "--goal-id", "goal-lease", "--todo-id", "todo_alpha", "--owner", "agent-lease",
        "--idempotency-key", "turn-1", "--expected-version", "7",
      ],
    ],
    [
      { action: "inspect", todoId: "todo_alpha" },
      ["inspect", "--goal-id", "goal-lease", "--todo-id", "todo_alpha"],
    ],
  ]
  for (const [request, suffix] of cases) {
    assert.deepEqual(buildTaskLeaseArgs(binding, request), [...prefix, ...suffix])
  }
})


test("task-lease mutations require session authority and capability before CLI execution", async () => {
  const calls = []
  const runCli = async (...args) => {
    calls.push(args)
    return {
      stdout: JSON.stringify({ ok: true, schema_version: "task_lease_v0", action: "acquire" }),
      returncode: 0,
    }
  }
  const request = { action: "acquire", todoId: "todo_alpha", idempotencyKey: "turn-1" }
  const cases = [
    [null, "missing_goal_binding", taskLeaseAuthority()],
    [taskLeaseBinding({ goalId: "" }), "authority_mismatch", taskLeaseAuthority()],
    [taskLeaseBinding({ terminal: true }), "inactive_goal_binding"],
    [taskLeaseBinding({ agentId: "" }), "authority_mismatch", taskLeaseAuthority()],
    [
      taskLeaseBinding({ availableCapabilities: [] }),
      "capability_not_advertised",
      taskLeaseAuthority({ availableCapabilities: [] }),
    ],
  ]
  for (const [binding, errorCode, authority = taskLeaseAuthority()] of cases) {
    const result = await runPiTaskLease(binding, request, runCli, authority)
    assert.equal(result.ok, false)
    assert.equal(result.error_code, errorCode)
  }
  const missingHostAuthority = await runPiTaskLease(taskLeaseBinding(), request, runCli)
  assert.equal(missingHostAuthority.error_code, "authority_not_bound")
  const authorityMismatch = await runPiTaskLease(
    taskLeaseBinding(),
    { ...request, goalId: "goal-other" },
    runCli,
    taskLeaseAuthority(),
  )
  assert.equal(authorityMismatch.error_code, "authority_mismatch")
  const invalidForm = await runPiTaskLease(
    taskLeaseBinding(),
    { ...request, ttlSeconds: 86401 },
    runCli,
    taskLeaseAuthority(),
  )
  assert.equal(invalidForm.error_code, "invalid_request")
  assert.equal(calls.length, 0)
})


test("inspect is read-only and preserves a compact typed receipt", async () => {
  const calls = []
  const runCli = async (...args) => {
    calls.push(args)
    return {
      stdout: JSON.stringify({
        ok: true,
        schema_version: "task_lease_v0",
        action: "inspect",
        active: false,
        lease: null,
        lease_path: "synthetic-private-lease-path/todo_alpha.json",
      }),
      returncode: 0,
    }
  }
  const result = await runPiTaskLease(
    taskLeaseBinding({ availableCapabilities: [] }),
    { action: "inspect", todoId: "todo_alpha" },
    runCli,
    taskLeaseAuthority({ availableCapabilities: [] }),
  )
  assert.deepEqual(result, {
    ok: true,
    schema_version: "task_lease_v0",
    action: "inspect",
    active: false,
    lease: null,
  })
  assert.deepEqual(calls[0][0], [
    "--registry", "registry.json", "--format", "json", "task-lease", "inspect",
    "--goal-id", "goal-lease", "--todo-id", "todo_alpha",
  ])
  assert.equal(calls[0][1], "project")
})


test("non-zero workspace-lease and CAS failures stay typed and omit private paths", async () => {
  const conflict = {
    ok: false,
    schema_version: "task_lease_v0",
    action: "acquire",
    error: "write workspace collides with another active task lease",
    error_code: "workspace_lease_conflict",
    conflicts: [{
      todo_id: "todo_beta",
      owner: "agent-other",
      write_scopes: ["src/**"],
      lease_path: "synthetic-private-lease-path/todo_beta.json",
    }],
    lease_path: "synthetic-private-lease-path/todo_alpha.json",
  }
  const first = await runPiTaskLease(
    taskLeaseBinding(),
    { action: "acquire", todoId: "todo_alpha", idempotencyKey: "turn-1", writeScopes: ["src/**"] },
    async () => ({
      stdout: JSON.stringify({ ok: true, schema_version: "task_lease_v0", action: "acquire" }),
      returncode: 0,
    }),
    taskLeaseAuthority(),
  )
  assert.equal(first.ok, true)
  const second = await runPiTaskLease(
    taskLeaseBinding(),
    { action: "acquire", todoId: "todo_beta", idempotencyKey: "turn-2", writeScopes: ["src/**"] },
    async () => ({ stdout: JSON.stringify(conflict), returncode: 1 }),
    taskLeaseAuthority(),
  )
  assert.equal(second.error_code, "workspace_lease_conflict")
  assert.deepEqual(second.conflicts, [{ todo_id: "todo_beta", owner: "agent-other", write_scopes: ["src/**"] }])
  assert.equal(JSON.stringify(second).includes("lease_path"), false)

  const cas = await runPiTaskLease(
    taskLeaseBinding(),
    { action: "renew", todoId: "todo_alpha", idempotencyKey: "turn-1", expectedVersion: 8 },
    async () => ({
      stdout: JSON.stringify({
        ok: false,
        schema_version: "task_lease_v0",
        action: "renew",
        error: "lease owner or idempotency key mismatch",
        error_code: "lease_cas_mismatch",
        expected_version: 8,
        actual_version: 9,
        lease_path: "synthetic-private-lease-path/todo_alpha.json",
      }),
      returncode: 1,
    }),
    taskLeaseAuthority(),
  )
  assert.equal(cas.error_code, "lease_cas_mismatch")
  assert.equal(cas.expected_version, 8)
  assert.equal(cas.actual_version, 9)
  assert.equal(JSON.stringify(cas).includes("synthetic-private-lease-path"), false)
})


test("task-lease transport and malformed payloads fail closed", async () => {
  const request = { action: "inspect", todoId: "todo_alpha" }
  const cases = [
    [async () => { throw new Error("socket unavailable") }, "transport_error"],
    [async () => ({ stdout: "not-json", returncode: 0 }), "protocol_error"],
    [async () => ({
      stdout: JSON.stringify({ ok: true, schema_version: "task_lease_v0", action: "renew" }),
      returncode: 0,
    }), "protocol_error"],
  ]
  for (const [runCli, errorCode] of cases) {
    const result = await runPiTaskLease(taskLeaseBinding(), request, runCli, taskLeaseAuthority())
    assert.equal(result.ok, false)
    assert.equal(result.error_code, errorCode)
  }
})


test("host-bound Pi authority rejects agent and capability rebinding before lease transport", async () => {
  const store = createMemoryBindingStore()
  const loop = createGoalLoop({
    quotaProbe: async () => ({ should_run: false }),
    sendMessage: () => {},
    setTimer: () => null,
    clearTimer: () => {},
  })
  const authorityA = {
    ...testAuthority("session-authority", "goal-a"),
    availableCapabilities: [],
  }
  loop.bind("session-authority", {
    store,
    authority: authorityA,
    isIdle: () => true,
    notify: () => {},
  })
  await loop.activate("session-authority", {
    activationToken: authorityA.token,
    goalId: authorityA.goalId,
    agentId: authorityA.agentId,
    registryPath: authorityA.registryPath,
    availableCapabilities: authorityA.availableCapabilities,
    taskBody: "agent A body",
  })

  const calls = []
  let activationFailure = null
  try {
    await loop.activate("session-authority", {
      activationToken: authorityA.token,
      goalId: "goal-b",
      agentId: "agent-b",
      registryPath: "/workspace/other-registry.json",
      availableCapabilities: ["task_lease_v0"],
      taskBody: "spoofed agent B body",
    })
  } catch (error) {
    activationFailure = error
  }
  assert.equal(activationFailure?.code, "authority_mismatch")
  const binding = await store.read("session-authority")
  assert.equal(binding.goalId, "goal-a")
  assert.equal(binding.agentId, "agent-test")
  assert.deepEqual(binding.availableCapabilities, [])

  // A caller must not continue into the lease facade after the authority
  // failure; the transport is therefore never given the spoofed owner.
  if (!activationFailure) {
    await runPiTaskLease(binding, {
      action: "acquire",
      todoId: "todo_beta",
      idempotencyKey: "spoofed-turn",
    }, async (...args) => {
      calls.push(args)
      return { stdout: "", returncode: 1 }
    }, authorityA)
  }
  assert.equal(calls.length, 0)

  const tampered = { ...(await store.read("session-authority")), agentId: "agent-b" }
  const tamperedResult = await runPiTaskLease(
    tampered,
    { action: "acquire", todoId: "todo_beta", idempotencyKey: "spoofed-turn" },
    async (...args) => {
      calls.push(args)
      return { stdout: "", returncode: 1 }
    },
    authorityA,
  )
  assert.equal(tamperedResult.error_code, "authority_mismatch")
  assert.equal(calls.length, 0)
})

test("hard pause stays disarmed across idle events until explicit resume and fresh admission", async () => {
  const fixture = harness({ should_run: false, scheduler_hint: { action: "stop_until_explicit_resume" } })
  fixture.loop.bind("paused", fixture.services)
  await fixture.activate("paused")
  await fixture.loop.settle("paused")
  fixture.setDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  for (let i = 0; i < 3; i++) await fixture.loop.settle("paused")
  assert.equal(fixture.calls.quota, 1)
  assert.equal(fixture.calls.send, 0)
  assert.equal(fixture.scheduled.length, 0)
  await fixture.loop.resume("paused")
  assert.equal(fixture.calls.quota, 2)
  assert.equal(fixture.calls.send, 1)
})

test("idle resume starts fresh admission without waiting for a pre-pause quota result", async t => {
  let release
  let started
  const ready = new Promise(resolve => { started = resolve })
  const fixture = harness(() => { started(); return new Promise(resolve => { release = resolve }) })
  t.after(() => { release?.({ should_run: true }); fixture.loop.dispose() })
  fixture.loop.bind("race", fixture.services)
  await fixture.activate("race")
  const pending = fixture.loop.settle("race")
  await ready
  await fixture.loop.interrupt("race")
  fixture.setDecision({ should_run: false, scheduler_hint: { action: "stop_until_explicit_resume" } })
  await fixture.loop.resume("race")
  assert.equal(fixture.calls.quota, 2, "resume must obtain fresh admission before the old probe returns")
  assert.equal((await fixture.store.read("race")).autoResume, false)
  release({ should_run: true, scheduler_hint: { action: "run_now" } })
  await pending
  assert.equal(fixture.calls.send, 0)
  fixture.setDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await fixture.loop.resume("race")
  assert.equal(fixture.calls.send, 1)
})

test("scheduler run_now never overrides denied admission", async () => {
  const fixture = harness({ should_run: false, scheduler_hint: { action: "run_now" } })
  fixture.loop.bind("denied", fixture.services)
  await fixture.activate("denied")
  await fixture.loop.settle("denied")
  assert.equal(fixture.calls.send, 0)
})

test("cancelled timer cannot steal the replacement wake after explicit resume", async () => {
  const fixture = harness(backoffDecision())
  fixture.loop.bind("timer", fixture.services)
  await fixture.activate("timer")
  await fixture.loop.settle("timer")
  const oldTimer = fixture.scheduled.at(-1)
  await fixture.loop.interrupt("timer")
  await fixture.loop.resume("timer")
  const replacement = fixture.scheduled.at(-1)
  const probes = fixture.calls.quota
  await oldTimer.callback()
  assert.equal(fixture.calls.quota, probes)
  fixture.setDecision({ should_run: true, scheduler_hint: { action: "run_now" } })
  await replacement.callback()
  assert.equal(fixture.calls.send, 1)
})

test("file-backed Core pause survives a new loop instance and resume rechecks admission", async () => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-pause-"))
  try {
    const store = createBindingStore(root)
    const first = harness({ should_run: false, scheduler_hint: { action: "stop_until_explicit_resume" } })
    first.loop.bind("durable", { ...first.services, store })
    await first.activate("durable")
    await first.loop.settle("durable")
    first.loop.dispose()
    const second = harness({ should_run: true, scheduler_hint: { action: "run_now" } })
    second.loop.bind("durable", { ...second.services, store: createBindingStore(root) })
    await second.loop.settle("durable")
    assert.equal(second.calls.quota, 0)
    await second.loop.resume("durable")
    assert.equal(second.calls.quota, 1)
    assert.equal(second.calls.send, 1)
    second.loop.dispose()
  } finally { await fs.rm(root, { recursive: true, force: true }) }
})


test("explicit pause deduplicates concurrent calls and preserves pause reason", async () => {
  const f = harness({ should_run: true })
  f.loop.bind("owner", f.services)
  await f.activate("owner")
  await f.loop.settle("owner")
  const before = await f.store.read("owner")
  await Promise.all([f.loop.pause("owner", "explicit_pause"), f.loop.pause("owner", "explicit_pause")])
  await f.loop.pause("owner", "explicit_pause")
  await f.loop.userPrompt("owner", before.lastInjectedPrompt)
  await f.loop.userPrompt("owner", "expanded input")
  const paused = await f.store.read("owner")
  assert.equal(paused.autoResume, false)
  assert.equal(paused.generation, before.generation + 1)
  assert.equal(paused.pauseReason, "explicit_pause")
  assert.equal(f.calls.notify, 2) // activation + one pause
  await f.loop.settle("owner")
  assert.equal(f.calls.send, 1)
})

for (const failure of ["read", "write", "cas"]) {
  test("explicit pause " + failure + " failure keeps dispatch revoked until successful resume", async () => {
    const f = harness(backoffDecision())
    const notices = []
    const inner = f.store
    let fail = false, failResume = false
    const store = {
      read: key => {
        if (fail && failure === "read") throw new Error("synthetic read failure")
        return inner.read(key)
      },
      write: (key, changes, expected) => {
        if (fail && changes.autoResume === false) {
          if (failure === "write") throw new Error("synthetic write failure")
          if (failure === "cas") return null
        }
        if (failResume && changes.autoResume === true) throw new Error("synthetic resume failure")
        return inner.write(key, changes, expected)
      },
    }
    f.loop.bind("fault", {...f.services, store, notify: (message, kind) => notices.push({message, kind})})
    await f.activate("fault")
    await f.loop.settle("fault")
    const timer = f.scheduled.at(-1)
    fail = true
    await f.loop.pause("fault", "explicit_pause")
    fail = false
    assert.equal((await inner.read("fault")).autoResume, true, "persistence did not succeed")
    assert.equal(notices.at(-1).kind, "error")
    assert.match(notices.at(-1).message, /could not be saved/)
    assert.equal(timer.cleared, true)
    f.setDecision({ should_run: true })
    await timer.callback()
    await f.loop.settle("fault")
    assert.equal(f.calls.quota, 1)
    assert.equal(f.calls.send, 0)
    failResume = true
    await assert.rejects(f.loop.resume("fault"), /resume failure/)
    await f.loop.settle("fault")
    assert.equal(f.calls.send, 0)
    failResume = false
    await f.loop.resume("fault")
    assert.equal(f.calls.quota, 2)
    assert.equal(f.calls.send, 1)
  })
}

test("explicit pause fences a committed dispatch while its pause cannot be persisted", async () => {
  const f = harness({ should_run: true })
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  let failPause = false
  const store = {
    read: key => f.store.read(key),
    async write(key, changes, expected) {
      if (failPause && changes.autoResume === false) throw new Error("synthetic pause failure")
      const result = await f.store.write(key, changes, expected)
      if (changes.lastInjectedPrompt) {
        entered.resolve()
        await release.promise
      }
      return result
    },
  }
  f.loop.bind("dispatch", {...f.services, store})
  await f.activate("dispatch")
  const pending = f.loop.settle("dispatch")
  await entered.promise
  failPause = true
  await f.loop.pause("dispatch", "explicit_pause")
  release.resolve()
  await pending
  assert.equal(f.calls.send, 0)
  assert.equal(f.scheduled.length, 0)
})

test("explicit pause revokes synchronously while its state read is pending", async () => {
  const probe = Promise.withResolvers(), probeStarted = Promise.withResolvers()
  const readStarted = Promise.withResolvers(), releaseRead = Promise.withResolvers()
  const f = harness(() => { probeStarted.resolve(); return probe.promise })
  let blockRead = false
  const store = {
    async read(key) {
      if (blockRead) {
        blockRead = false
        readStarted.resolve()
        await releaseRead.promise
      }
      return f.store.read(key)
    },
    write: (...args) => f.store.write(...args),
  }
  f.loop.bind("pending", {...f.services, store})
  await f.activate("pending")
  const evaluation = f.loop.settle("pending")
  await probeStarted.promise
  blockRead = true
  const pause = f.loop.pause("pending", "explicit_pause")
  await readStarted.promise
  probe.resolve({ should_run: true })
  await evaluation
  assert.equal(f.calls.send, 0)
  releaseRead.resolve()
  await pause
  assert.equal((await f.store.read("pending")).autoResume, false)
})

test("a newer activation fences a delayed explicit-pause read", async () => {
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  const f = harness({ should_run: true })
  let blockRead = false
  const store = {
    async read(key) {
      if (blockRead) {
        blockRead = false
        entered.resolve()
        await release.promise
      }
      return f.store.read(key)
    },
    write: (...args) => f.store.write(...args),
  }
  f.loop.bind("replacement", {...f.services, store})
  await f.activate("replacement")
  blockRead = true
  const pause = f.loop.pause("replacement", "explicit_pause")
  await entered.promise
  await f.activate("replacement", {taskBody: "new task"})
  release.resolve()
  await pause
  await f.loop.settle("replacement")
  assert.equal((await f.store.read("replacement")).autoResume, true)
  assert.deepEqual(f.calls.messages, ["new task"])
})

test("explicit pause revocation is scoped to its session and survives a runtime restart on disk", async t => {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-input-pause-"))
  t.after(() => fs.rm(root, {recursive: true, force: true}))
  const store = createBindingStore(root)
  const f = harness({ should_run: true })
  for (const key of ["a", "b"]) {
    f.loop.bind(key, {...f.services, store})
    await f.activate(key)
  }
  await f.loop.pause("a", "explicit_pause")
  await f.loop.settle("a")
  await f.loop.settle("b")
  assert.equal(f.calls.send, 1)
  f.loop.dispose()
  const restarted = harness({ should_run: true })
  restarted.loop.bind("a", {...restarted.services, store: createBindingStore(root)})
  await restarted.loop.settle("a")
  assert.equal(restarted.calls.quota, 0)
  assert.equal(restarted.calls.send, 0)
  await restarted.loop.resume("a")
  assert.equal(restarted.calls.quota, 1)
  assert.equal(restarted.calls.send, 1)
  restarted.loop.dispose()
})

test("new explicit pause during resume does not coalesce into the pre-resume pause", async () => {
  const f = harness({ should_run: true })
  const firstPause = Promise.withResolvers(), releasePause = Promise.withResolvers()
  const resuming = Promise.withResolvers(), releaseResume = Promise.withResolvers()
  let gatePause = true, gateResume = false
  const store = {
    read: key => f.store.read(key),
    async write(key, changes, expected) {
      if (changes.autoResume === false && gatePause) {
        gatePause = false
        firstPause.resolve()
        await releasePause.promise
      }
      if (changes.autoResume === true && gateResume) {
        resuming.resolve()
        await releaseResume.promise
      }
      return f.store.write(key, changes, expected)
    },
  }
  f.loop.bind("overlap", {...f.services, store})
  await f.activate("overlap")
  const oldPause = f.loop.pause("overlap", "explicit_pause")
  await firstPause.promise
  gateResume = true
  const resume = f.loop.resume("overlap")
  await resuming.promise
  const newPause = f.loop.pause("overlap", "explicit_pause")
  releaseResume.resolve()
  await resume
  releasePause.resolve()
  await Promise.all([oldPause, newPause])
  assert.equal((await f.store.read("overlap")).autoResume, false)
  await f.loop.settle("overlap")
  assert.equal(f.calls.send, 0)
})

for (const operation of ["resume", "activation"]) {
  for (const phase of ["read", "write"]) {
    test(`explicit pause during a pending ${operation} ${phase} stays paused after restart`, async t => {
      const root = await fs.mkdtemp(path.join(os.tmpdir(), "pi-rearm-pause-"))
      t.after(() => fs.rm(root, { recursive: true, force: true }))
      const disk = createBindingStore(root)
      const f = harness({ should_run: true })
      t.after(() => f.loop.dispose())
      f.loop.bind("durable-race", { ...f.services, store: disk })
      await f.activate("durable-race", { autoResume: false, pauseReason: "aborted" })
      const paused = await disk.read("durable-race")
      const entered = Promise.withResolvers(), release = Promise.withResolvers()
      let blockRead = phase === "read", blockWrite = phase === "write"
      let pendingRead = false, pendingWrite = false
      const store = {
        async read(key) {
          if (blockRead) {
            blockRead = false
            pendingRead = true
            entered.resolve()
            await release.promise
            pendingRead = false
            return paused
          }
          if (pendingRead || pendingWrite) return paused
          return disk.read(key)
        },
        async write(key, changes, expected) {
          if (blockWrite && changes.autoResume === true) {
            blockWrite = false
            pendingWrite = true
            entered.resolve()
            await release.promise
            pendingWrite = false
          }
          return disk.write(key, changes, expected)
        },
      }
      f.loop.bind("durable-race", { ...f.services, store })
      const rearm = operation === "resume"
        ? f.loop.resume("durable-race") : f.activate("durable-race")
      await entered.promise
      const first = f.loop.pause("durable-race", "explicit_pause")
      const duplicate = f.loop.pause("durable-race", "explicit_pause")
      await f.loop.settle("durable-race")
      assert.equal(f.calls.send, 0, "explicit pause revokes dispatch before the older operation finishes")
      release.resolve()
      assert.equal(await rearm, null, "the older operation cannot report a successful re-arm")
      await Promise.all([first, duplicate])
      const saved = await disk.read("durable-race")
      assert.equal(saved.autoResume, false, "newer pause must be persisted after the older re-arm")
      assert.equal(saved.pauseReason, phase === "read" ? "aborted" : "explicit_pause")
      await f.loop.pause("durable-race", "explicit_pause")
      assert.equal((await disk.read("durable-race")).generation, saved.generation)
      f.loop.dispose()

      const restarted = harness({ should_run: true })
      t.after(() => restarted.loop.dispose())
      restarted.loop.bind("durable-race", { ...restarted.services, store: createBindingStore(root) })
      await restarted.loop.settle("durable-race")
      assert.equal(restarted.calls.quota, 0)
      assert.equal(restarted.calls.send, 0)
      await restarted.loop.resume("durable-race")
      assert.equal(restarted.calls.quota, 1, "a later explicit resume obtains fresh admission")
      assert.equal(restarted.calls.send, 1)
    })
  }
}

test("explicit pause waits for an older activation even after a newer re-arm finishes", async () => {
  const f = harness({ should_run: true })
  f.loop.bind("multiple", f.services)
  await f.activate("multiple", { autoResume: false })
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  let block = true
  const store = {
    read: key => f.store.read(key),
    async write(key, changes, expected) {
      if (block && changes.autoResume === true) {
        block = false
        entered.resolve()
        await release.promise
      }
      return f.store.write(key, changes, expected)
    },
  }
  f.loop.bind("multiple", { ...f.services, store })
  const older = f.activate("multiple")
  await entered.promise
  await f.activate("multiple")
  const pause = f.loop.pause("multiple", "explicit_pause")
  await f.loop.settle("multiple")
  assert.equal(f.calls.send, 0)
  release.resolve()
  await Promise.all([older, pause])
  assert.equal((await f.store.read("multiple")).autoResume, false)
  await f.loop.settle("multiple")
  assert.equal(f.calls.quota, 0)
  f.loop.dispose()
})

test("a later explicit resume supersedes explicit pause waiting for an older resume", async () => {
  const f = harness({ should_run: true })
  f.loop.bind("later", f.services)
  await f.activate("later", { autoResume: false })
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  let block = true
  const store = {
    read: key => f.store.read(key),
    async write(key, changes, expected) {
      if (block && changes.autoResume === true) {
        block = false
        entered.resolve()
        await release.promise
      }
      return f.store.write(key, changes, expected)
    },
  }
  f.loop.bind("later", { ...f.services, store })
  const older = f.loop.resume("later")
  await entered.promise
  const pause = f.loop.pause("later", "explicit_pause")
  assert.ok(await f.loop.resume("later"))
  release.resolve()
  await Promise.all([older, pause])
  assert.equal((await f.store.read("later")).autoResume, true)
  assert.equal(f.calls.quota, 1)
  assert.equal(f.calls.send, 1)
  f.loop.dispose()
})

test("a failed pending resume does not prevent explicit pause from retaining a saved pause", async () => {
  const f = harness({ should_run: true })
  f.loop.bind("failed-rearm", f.services)
  await f.activate("failed-rearm", { autoResume: false, pauseReason: "aborted" })
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  const store = {
    read: key => f.store.read(key),
    async write(key, changes, expected) {
      if (changes.autoResume === true) {
        entered.resolve()
        await release.promise
        throw new Error("synthetic resume failure")
      }
      return f.store.write(key, changes, expected)
    },
  }
  f.loop.bind("failed-rearm", { ...f.services, store })
  const failed = assert.rejects(f.loop.resume("failed-rearm"), /synthetic resume failure/)
  await entered.promise
  const pause = f.loop.pause("failed-rearm", "explicit_pause")
  release.resolve()
  await Promise.all([failed, pause])
  assert.equal((await f.store.read("failed-rearm")).autoResume, false)
  assert.equal((await f.store.read("failed-rearm")).pauseReason, "aborted")
  assert.equal(f.calls.notify, 1, "no false unsaved-pause warning or resume notification")
  f.loop.bind("failed-rearm", f.services)
  await f.loop.resume("failed-rearm")
  assert.equal(f.calls.send, 1)
  f.loop.dispose()
})

test("failed explicit pause read keeps a pending resume locally revoked", async t => {
  const f = harness({ should_run: true })
  t.after(() => f.loop.dispose())
  f.loop.bind("read-failure", f.services)
  await f.activate("read-failure", { autoResume: false })
  const entered = Promise.withResolvers(), release = Promise.withResolvers()
  let failRead = false, blockWrite = true
  const notices = []
  const store = {
    read(key) {
      if (failRead) throw new Error("synthetic pause read failure")
      return f.store.read(key)
    },
    async write(key, changes, expected) {
      if (blockWrite && changes.autoResume === true) {
        blockWrite = false
        entered.resolve()
        await release.promise
      }
      return f.store.write(key, changes, expected)
    },
  }
  f.loop.bind("read-failure", { ...f.services, store, notify: (...args) => notices.push(args) })
  const resume = f.loop.resume("read-failure")
  await entered.promise
  failRead = true
  const pause = f.loop.pause("read-failure", "explicit_pause")
  release.resolve()
  await Promise.all([resume, pause])
  failRead = false
  assert.ok(notices.some(([text, kind]) => kind === "error" && /could not be saved/.test(text)))
  await f.loop.settle("read-failure")
  assert.equal(f.calls.quota, 0)
  assert.equal(f.calls.send, 0)
  await f.loop.resume("read-failure")
  assert.equal(f.calls.quota, 1)
  assert.equal(f.calls.send, 1)
})

test("busy resume defers admission until the host settles", async () => {
  const f = harness({ should_run: true })
  let idle = false
  f.loop.bind("busy", { ...f.services, isIdle: () => idle })
  await f.activate("busy", { autoResume: false, pauseReason: "aborted" })
  await f.loop.resume("busy")
  assert.equal((await f.store.read("busy")).autoResume, true)
  assert.equal(f.calls.quota, 0)
  assert.equal(f.calls.send, 0)
  assert.equal(f.scheduled.length, 0)
  idle = true
  await f.loop.settle("busy")
  assert.equal(f.calls.quota, 1)
  assert.equal(f.calls.send, 1)
})

for (const decision of [backoffDecision(), new Error("synthetic quota failure")]) {
  test(`idle resume restores bounded checks after ${decision instanceof Error ? "probe failure" : "a dependency wait"}`, async () => {
    const f = harness(decision)
    f.loop.bind("retry", f.services)
    await f.activate("retry", { autoResume: false })
    await f.loop.resume("retry")
    assert.equal(f.calls.quota, 1)
    assert.equal(f.calls.send, 0)
    assert.equal(f.scheduled.length, 1)
    assert.ok(f.scheduled[0].delayMs >= 60_000)
    f.setDecision({ should_run: true })
    await f.scheduled[0].callback()
    assert.equal(f.calls.quota, 2)
    assert.equal(f.calls.send, 1)
    f.loop.dispose()
  })
}

test("idle resume cannot override denied quota with a run_now hint", async () => {
  const f = harness({ should_run: false, scheduler_hint: { action: "run_now" } })
  f.loop.bind("denied-resume", f.services)
  await f.activate("denied-resume", { autoResume: false })
  await f.loop.resume("denied-resume")
  assert.equal(f.calls.quota, 1)
  assert.equal(f.calls.send, 0)
  assert.equal(f.scheduled.length, 0)
})

test("settle coalesces with resumed admission even after the old evaluation finishes", async t => {
  const oldProbe = Promise.withResolvers(), newProbe = Promise.withResolvers()
  const oldStarted = Promise.withResolvers(), newStarted = Promise.withResolvers()
  const f = harness(count => {
    if (count === 1) { oldStarted.resolve(); return oldProbe.promise }
    newStarted.resolve()
    return newProbe.promise
  })
  t.after(() => { oldProbe.resolve({ should_run: true }); newProbe.resolve({ should_run: true }); f.loop.dispose() })
  f.loop.bind("coalesced", f.services)
  await f.activate("coalesced")
  const old = f.loop.settle("coalesced")
  await oldStarted.promise
  await f.loop.interrupt("coalesced")
  const resumed = f.loop.resume("coalesced")
  // The original implementation returns without starting any new probe.
  await Promise.race([newStarted.promise, resumed])
  assert.equal(f.calls.quota, 2)
  oldProbe.resolve({ should_run: true })
  await old
  const first = f.loop.settle("coalesced"), second = f.loop.settle("coalesced")
  newProbe.resolve({ should_run: true })
  await Promise.all([resumed, first, second])
  assert.equal(f.calls.quota, 2)
  assert.equal(f.calls.send, 1)
})

for (const boundary of ["input", "shutdown"]) {
  test(`${boundary} revokes an idle resume while its fresh probe is pending`, async t => {
    const entered = Promise.withResolvers(), release = Promise.withResolvers()
    const f = harness(() => { entered.resolve(); return release.promise })
    t.after(() => { release.resolve({ should_run: true }); f.loop.dispose() })
    f.loop.bind("revoked", f.services)
    await f.activate("revoked", { autoResume: false })
    const resumed = f.loop.resume("revoked")
    await Promise.race([entered.promise, resumed])
    assert.equal(f.calls.quota, 1)
    if (boundary === "input") await f.loop.ownerInput("revoked")
    else f.loop.dispose()
    release.resolve({ should_run: true })
    await resumed
    assert.equal(f.calls.send, 0)
    assert.equal(f.scheduled.length, 0)
  })
}

test("missing bindings and rejected resume writes never obtain admission", async () => {
  const f = harness({ should_run: true })
  assert.equal(await f.loop.resume("unbound"), null)
  f.loop.bind("missing", f.services)
  assert.equal(await f.loop.resume("missing"), null)
  assert.equal(await f.store.read("missing"), null)
  f.loop.bind("rejected", f.services)
  await f.activate("rejected", { autoResume: false })
  f.loop.bind("rejected", { ...f.services, store: {
    read: key => f.store.read(key), write: async () => null,
  } })
  assert.equal(await f.loop.resume("rejected"), null)
  assert.equal((await f.store.read("rejected")).autoResume, false)
  assert.equal(f.calls.quota, 0)
  assert.equal(f.calls.send, 0)
})

test("Pi accepts legacy direct stops but rejects conflicting probe identities", async () => {
  const binding = {goalId: "goal-a", agentId: "agent-a"}
  for (const stop of [terminalDecision(), {scheduler_hint: {action: "stop_until_explicit_resume"}}]) {
    assert.deepEqual(await resolveQuotaDecisionEnvelope(stop, binding), stop)
    const matched = {...stop, goal_id: "goal-a", agent_identity: {agent_id: "agent-a"}}
    assert.deepEqual(await resolveQuotaDecisionEnvelope(matched, binding), matched)
    for (const conflict of [{agent_id: "agent-b"}, {agent_identity: {agent_id: "agent-b"}}, {goal_id: "goal-b"}]) {
      await assert.rejects(resolveQuotaDecisionEnvelope({...matched, ...conflict}, binding), /Pi probe/)
    }
  }
  const paused = {should_run: false, heartbeat_receipt: {}, scheduler_hint: {action: "stop_until_explicit_resume"}}
  assert.deepEqual(await resolveQuotaDecisionEnvelope(paused, binding), paused)
})

test("resolveQuotaDecisionEnvelope unwraps context_capture_navigation_v1 fail-closed", async () => {
  const direct = { ok: true, should_run: true }
  assert.deepEqual(await resolveQuotaDecisionEnvelope(direct), direct)
  const binding = {goalId: "goal-a", agentId: "agent-a"}
  assert.deepEqual(await resolveQuotaDecisionEnvelope(direct, binding), direct)
  for (const conflict of [{heartbeat_receipt: {}}, {goal_id: "goal-b"}, {agent_id: "agent-b"}]) {
    await assert.rejects(resolveQuotaDecisionEnvelope({...direct, ...conflict}, binding), /Pi probe/)
  }

  const dir = await fs.mkdtemp(path.join(os.tmpdir(), "pi-quota-envelope-"))
  try {
    const payloadPath = path.join(dir, "required-context.json")
    const payloadText = JSON.stringify({
      ok: true,
      should_run: true,
      effective_action: "normal_run",
      scheduler_hint: { action: "run_now" },
    })
    await fs.writeFile(payloadPath, payloadText, "utf8")
    const sha256 = createHash("sha256").update(payloadText, "utf8").digest("hex")
    const readerPath = path.join(dir, "required-context.reader.json")
    await fs.writeFile(readerPath, JSON.stringify({
      schema_version: "context_capture_read_reference_v1",
      path: payloadPath,
      sha256,
    }), "utf8")

    const unwrapped = await resolveQuotaDecisionEnvelope({
      ok: true,
      schema_version: "context_capture_navigation_v1",
      reference_file: readerPath,
    })
    assert.equal(unwrapped.should_run, true)
    assert.equal(unwrapped.effective_action, "normal_run")

    const nav = {ok: true, schema_version: "context_capture_navigation_v1", reference_file: readerPath}
    const ref = {schema_version: "context_capture_read_reference_v1", path: payloadPath, sha256}
    await assert.rejects(resolveQuotaDecisionEnvelope(nav, binding), /Pi probe/)
    await assert.rejects(resolveQuotaDecisionEnvelope(ref, binding), /Pi probe/)
    for (const malformed of [
      {...ref, sha256: undefined}, {...ref, sha256: ""}, {...ref, schema_version: "unexpected"},
      {...ref, selection: {}}, {...direct},
    ]) {
      await fs.writeFile(readerPath, JSON.stringify(malformed))
      await assert.rejects(resolveQuotaDecisionEnvelope(nav))
    }
    await assert.rejects(resolveQuotaDecisionEnvelope({...nav, reference_file: "", should_run: true}))
    await assert.rejects(resolveQuotaDecisionEnvelope({...ref, sha256: undefined}))

    await fs.writeFile(readerPath, JSON.stringify({
      schema_version: "context_capture_read_reference_v1",
      path: payloadPath,
      sha256: "0".repeat(64),
    }), "utf8")
    await assert.rejects(
      () => resolveQuotaDecisionEnvelope({
        ok: true,
        schema_version: "context_capture_navigation_v1",
        reference_file: readerPath,
      }),
      /sha256 mismatch/,
    )
  } finally {
    await fs.rm(dir, { recursive: true, force: true })
  }
})
