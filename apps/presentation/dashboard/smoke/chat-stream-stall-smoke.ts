import assert from "node:assert/strict";

import {
  CHAT_STREAM_STALL_TIMEOUT_MS,
  ChatApiError,
  type ChatStreamEvent,
  resumeChatTurnStreaming,
  streamChatTurn,
} from "../src/data/chat.ts";

// A stuck SSE connection delivers headers and a first event, then no bytes at
// all, not even the service heartbeat. The reader must abandon it, resume from
// its cursor, and tell the pending reply it is reconnecting. A caller abort is
// different: it ends transport activity at any point and is never retried.
const encoder = new TextEncoder();
const originalFetch = globalThis.fetch;
const originalSetTimeout = globalThis.setTimeout;
const eventsUrl = "/api/chat/sessions/s/turns/t/events";
const requests: string[] = [];
let serve: (url: URL, signal: AbortSignal | null | undefined) => Response;

function sseBlock(eventId: string, kind: string, payload: Record<string, unknown>) {
  return encoder.encode(`id: ${eventId}\nevent: ${kind}\ndata: ${JSON.stringify({ created_at: "2026-09-28T00:00:00Z", event_id: eventId, kind, payload, sequence: 1 })}\n\n`);
}

function silentAfter(first: Uint8Array | null, signal: AbortSignal | null | undefined) {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      if (first) controller.enqueue(first);
      signal?.addEventListener("abort", () => controller.error(new DOMException("aborted", "AbortError")), { once: true });
    },
  });
}

function isAbort(error: unknown) {
  return error instanceof DOMException && error.name === "AbortError";
}

globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url);
  requests.push(url.search);
  return serve(url, init?.signal);
}) as typeof fetch;

try {
  // A stalled stream resumes from its cursor.
  serve = (url, signal) => url.searchParams.has("after")
    ? new Response(sseBlock("event-2", "turn.completed", { response: { message: "done" } }), { status: 200 })
    : new Response(silentAfter(sseBlock("event-1", "turn.started", {}), signal), { status: 200 });
  const events: ChatStreamEvent[] = [];
  const started = Date.now();
  await streamChatTurn(eventsUrl, (event) => events.push(event), undefined, { stallTimeoutMs: 100 });
  assert.ok(Date.now() - started < 5_000, "a stalled stream is abandoned after the stall timeout");
  assert.deepEqual(requests, ["", "?after=event-1&recover=terminal"], "the reader resumes from the last delivered event");
  assert.deepEqual(events.map((event) => event.kind), ["turn.started", "agent.phase", "turn.completed"]);
  assert.equal(events[1].payload.method, "client/reconnect", "the pending reply learns it is reconnecting");
  assert.equal(events[1].event_id, "", "the local reconnect phase never moves the cursor");

  // A replayed delta, a late lower sequence and trailing data in the same packet cannot reopen the Turn.
  requests.length = 0;
  const frame = (id: string, kind: string, payload: Record<string, unknown>, extra: Record<string, unknown> = {}) =>
    `data: ${JSON.stringify({event_id: id, sequence: Number(id), kind, payload, ...extra})}\n\n`;
  const runningFrame = frame("10", "agent.phase", {label: "Running"});
  const delta = frame("11", "answer.delta", {text: "part"});
  const done = frame("12", "turn.completed", {response: {message: "final"}});
  serve = url => new Response(url.searchParams.has("after") ? delta + runningFrame + done + done + runningFrame : runningFrame + delta);
  const delivered: string[] = [];
  await streamChatTurn(eventsUrl, event => { if (event.event_id) delivered.push(event.event_id); });
  assert.deepEqual(delivered, ["10", "11", "12"]);
  assert.deepEqual(requests, ["", "?after=11&recover=terminal"]);

  requests.length = 0;
  const checkpoint = {step_outcomes: [{id: "work", kind: "tool", state: "failed", exit_code: 7, detail: "transient"}]};
  const response = {response: {schema_version: "loopx_chat_agent_response_v0", message: "verified", proposals: [], gate: null}};
  serve = url => new Response(url.searchParams.has("after")
    ? frame("4", "turn.completed", {response: {message: "stale"}}, {replay_after: "other"})
      + frame("4", "turn.completed", response, {...checkpoint, replay_after: "10"})
    : runningFrame);
  const projected: unknown[] = [];
  const recovered = await resumeChatTurnStreaming("s", "t", {onStepOutcomes: outcomes => projected.push(...outcomes)});
  assert.equal(recovered.response.message, "verified");
  assert.deepEqual(projected, [{id: "work", kind: "tool", state: "failed", exit_code: 7}]);
  assert.deepEqual(requests, ["", "?after=10&recover=terminal"]);

  // If the server sees the durable terminal after sending live progress, its echo must match
  // the last frame consumed on this connection. A stale echo cannot replace that progress.
  requests.length = 0;
  serve = url => new Response(url.searchParams.has("after")
    ? frame("12", "agent.phase", {label: "diagnostic"})
      + frame("8", "turn.completed", {response: {message: "stale"}}, {replay_after: "10"})
      + frame("15", "turn.completed", {response: {message: "wrong echo"}}, {replay_after: "10"})
      + frame("8", "turn.completed", response, {...checkpoint, replay_after: "12"})
      + frame("13", "agent.phase", {label: "late"})
    : runningFrame);
  const settled = await resumeChatTurnStreaming("s", "t", {});
  assert.equal(settled.response.message, "verified");
  assert.deepEqual(requests, ["", "?after=10&recover=terminal"]);

  // A caller abort from inside a delivered event ends the stream immediately.
  requests.length = 0;
  const inEvent = new AbortController();
  await assert.rejects(streamChatTurn(eventsUrl, () => inEvent.abort(), inEvent.signal, { stallTimeoutMs: 10_000 }), isAbort);
  assert.deepEqual(requests, [""], "a caller abort is not retried");

  // An abort that happened before the call opens no connection.
  requests.length = 0;
  const before = new AbortController();
  before.abort();
  const beforeEvents: ChatStreamEvent[] = [];
  await assert.rejects(streamChatTurn(eventsUrl, (event) => beforeEvents.push(event), before.signal), isAbort);
  assert.deepEqual(requests, [], "an already aborted caller opens no connection");
  assert.deepEqual(beforeEvents, []);

  // An abort during the retry backoff ends the wait and opens no new connection.
  requests.length = 0;
  serve = () => new Response("unavailable", { status: 503 });
  const backoff = new AbortController();
  const backoffEvents: ChatStreamEvent[] = [];
  const backoffStarted = Date.now();
  const backoffRun = streamChatTurn(eventsUrl, (event) => backoffEvents.push(event), backoff.signal);
  originalSetTimeout(() => backoff.abort(), 30);
  await assert.rejects(backoffRun, isAbort);
  assert.ok(Date.now() - backoffStarted < 250, "the backoff wait ends when the caller aborts");
  assert.deepEqual(requests, [""], "no connection opens after the caller aborts during backoff");
  assert.deepEqual(backoffEvents.map((event) => event.payload.method), ["client/reconnect"]);

  // An abort from the reconnect phase's own callback ends the stream without
  // sitting out the backoff.
  requests.length = 0;
  serve = () => new Response("unavailable", { status: 503 });
  const onPhase = new AbortController();
  let phaseAt = 0;
  const onPhaseRun = streamChatTurn(eventsUrl, (event) => {
    if (event.payload.method !== "client/reconnect") return;
    phaseAt = Date.now();
    onPhase.abort();
  }, onPhase.signal);
  await assert.rejects(onPhaseRun, isAbort);
  assert.ok(phaseAt > 0 && Date.now() - phaseAt < 200, "an abort from the reconnect callback skips the backoff");
  assert.deepEqual(requests, [""], "no connection opens after the reconnect callback aborts");

  // An abort while a read waits ends that read without reconnecting.
  requests.length = 0;
  serve = (_url, signal) => new Response(silentAfter(null, signal), { status: 200 });
  const reading = new AbortController();
  const readingRun = streamChatTurn(eventsUrl, () => {}, reading.signal, { stallTimeoutMs: 10_000 });
  originalSetTimeout(() => reading.abort(), 30);
  await assert.rejects(readingRun, isAbort);
  assert.deepEqual(requests, [""], "an abort during a read is not retried");

  // Four stalled connections end with the resume wrapper's typed recovery
  // error, like any other exhausted reconnect. Only the watchdog clock is
  // shortened; the retry backoff keeps its production delays.
  requests.length = 0;
  globalThis.setTimeout = ((handler: TimerHandler, timeout?: number, ...args: unknown[]) =>
    originalSetTimeout(handler, timeout === CHAT_STREAM_STALL_TIMEOUT_MS ? 50 : timeout, ...args)) as typeof setTimeout;
  const exhausted = await resumeChatTurnStreaming("s", "t").then(() => null, (error: unknown) => error);
  globalThis.setTimeout = originalSetTimeout;
  assert.equal(requests.length, 4, "the watchdog reconnects a bounded number of times");
  assert.ok(exhausted instanceof ChatApiError, "stall exhaustion is a typed Chat error, not a raw abort");
  assert.equal(exhausted.payload.reconnectable, true);
  assert.equal(exhausted.payload.session_id, "s");
  assert.equal(exhausted.payload.turn_id, "t");
  assert.equal(exhausted.payload.events_url, eventsUrl);
  assert.equal(exhausted.payload.reconnect_attempts, 4);

  // A process exit can close a healthy stream, then refuse connections while
  // its listener restarts. Recover the stored terminal event from the original
  // cursor; none of these requests may start a new Turn.
  requests.length = 0;
  serve = () => {
    if (requests.length === 1) return new Response(sseBlock("before-exit", "turn.started", {}));
    if (requests.length < 6) throw new TypeError("Load failed");
    return new Response(sseBlock("after-exit", "turn.failed", {
      error_code: "server_restarted", message: "Saved Turn was interrupted by service restart.",
    }));
  };
  const restarted = await resumeChatTurnStreaming("s", "t").then(() => null, (error: unknown) => error);
  assert.ok(restarted instanceof ChatApiError);
  assert.equal(restarted.payload.error_code, "server_restarted", "the stored outcome survives the listener outage");
  assert.deepEqual(requests, ["", ...Array(5).fill("?after=before-exit&recover=terminal")], "EOF and refused reads retain the original event cursor");

  // A longer outage remains bounded and offers the existing read-only recovery
  // route, even when the browser throws an untyped network exception.
  requests.length = 0;
  serve = () => { throw new TypeError("Load failed"); };
  const offline = await resumeChatTurnStreaming("s", "t").then(() => null, (error: unknown) => error);
  assert.ok(offline instanceof ChatApiError);
  assert.notEqual(offline.message, "Load failed");
  assert.equal(offline.payload.reconnectable, true);
  assert.equal(offline.payload.session_id, "s");
  assert.equal(offline.payload.turn_id, "t");
  assert.equal(offline.payload.events_url, eventsUrl);
  assert.equal(offline.payload.reconnect_attempts, 6);
  assert.equal(requests.length, 6, "a refused listener cannot cause unbounded reconnects");
} finally {
  globalThis.fetch = originalFetch;
  globalThis.setTimeout = originalSetTimeout;
}

console.log("chat-stream-stall-smoke: ok");
