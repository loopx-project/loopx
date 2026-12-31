import assert from "node:assert/strict";
import test from "node:test";

import {
  isOarSessionEndedTelemetry as runtimeIsOarSessionEndedTelemetry,
  publicOarStatusOrNone as runtimePublicOarStatusOrNone,
} from "../../loopx/control_plane/chat/chat_oar_runtime.ts";
import {
  isOarRootEvent,
  isOarSessionEndedTelemetry,
  publicOarStatusOrNone,
} from "../../loopx/control_plane/chat/chat_oar_status.ts";

test("chat_oar_runtime preserves direct re-exports from chat_oar_status", () => {
  assert.equal(runtimeIsOarSessionEndedTelemetry, isOarSessionEndedTelemetry);
  assert.equal(runtimePublicOarStatusOrNone, publicOarStatusOrNone);
});

test("isOarSessionEndedTelemetry scopes strictly to matching session_key", () => {
  assert.equal(
    isOarSessionEndedTelemetry({ session_key: "other", exited: true }, "sess-1"),
    false,
  );
  assert.equal(
    isOarSessionEndedTelemetry({ session_key: "sess-1", exited: true }, "sess-1"),
    true,
  );
  for (const status of ["closed", "released", "exited"]) {
    assert.equal(
      isOarSessionEndedTelemetry({ session_key: "sess-1", status }, "sess-1"),
      true,
    );
    assert.equal(
      isOarSessionEndedTelemetry({ session_key: "sess-1", status: { kind: status } }, "sess-1"),
      true,
    );
  }
  assert.equal(
    isOarSessionEndedTelemetry(
      { session_key: "sess-1", status: { kind: "running", released: true } },
      "sess-1",
    ),
    true,
  );
  assert.equal(
    isOarSessionEndedTelemetry(
      { session_key: "sess-1", status: { kind: "running", released: false } },
      "sess-1",
    ),
    false,
  );
});

test("publicOarStatusOrNone filters non-printable, out-of-range, and unknown fields", () => {
  assert.deepEqual(
    publicOarStatusOrNone(
      {
        session_key: "sess-1",
        status: { kind: "running", phase: { tool: "bash" } },
        model: "gpt-5.4",
        effort: "high",
        context_usage: { percent: 42.5 },
        persistence: { degraded: true, failed_record_count: 3 },
        internal_secret: "must-not-leak",
      },
      "sess-1",
    ),
    {
      kind: "running",
      model: "gpt-5.4",
      effort: "high",
      phase: "tool",
      context_percent: 42.5,
      persistence_degraded: true,
      failed_record_count: 3,
    },
  );

  assert.deepEqual(
    publicOarStatusOrNone(
      {
        session_key: "sess-1",
        status: { kind: "idle", lastTurnOutcome: { kind: "completed" } },
        model: "bad\u0007control",
        effort: "   ",
        context_usage: { percent: 101 },
        persistence: { degraded: true, failed_record_count: 0 },
      },
      "sess-1",
    ),
    {
      kind: "idle",
      last_outcome: "completed",
      persistence_degraded: true,
    },
  );

  assert.equal(
    publicOarStatusOrNone(
      { session_key: "sess-1", status: { kind: "starting" } },
      "sess-1",
    ),
    null,
  );
  assert.equal(
    publicOarStatusOrNone(
      { session_key: "sess-1", status: { kind: "running" }, exited: true },
      "sess-1",
    ),
    null,
  );
});

test("isOarRootEvent requires matching nativeSessionId and empty agentPath", () => {
  assert.equal(isOarRootEvent({ sessionId: "native-1", agentPath: [] }, "native-1"), true);
  assert.equal(
    isOarRootEvent({ sessionId: "native-1", agentPath: ["sub-1"] }, "native-1"),
    false,
  );
  assert.equal(isOarRootEvent({ sessionId: "native-2", agentPath: [] }, "native-1"), false);
  assert.equal(isOarRootEvent({ sessionId: "", agentPath: [] }, ""), false);
  assert.equal(isOarRootEvent({ sessionId: "native-1" }, "native-1"), false);
});
