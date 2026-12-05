import assert from "node:assert/strict";
import type { RawEvent } from "@botiverse/oar/browser";
import {
  canonicalOarBrandId,
  classifyTool,
  formatOarTurnFailure,
  getOarRuntimeConfigForm,
  listOarRuntimeBrands,
  listOarRuntimeConfigForms,
  reduceOarRecordsToView,
  resolveOarRuntimeBrand,
  toolActionLabel,
} from "../src/data/oar-observe.ts";

// 1) All 16 OAR brands resolve offline with SVG icons in both light & dark themes.
const lightBrands = listOarRuntimeBrands("light");
const darkBrands = listOarRuntimeBrands("dark");
assert.equal(lightBrands.length, 16);
assert.equal(darkBrands.length, 16);

assert.equal(canonicalOarBrandId("deepseek_harness_segment"), "dsh");
assert.equal(canonicalOarBrandId("claude-code"), "claude");
assert.equal(canonicalOarBrandId("agy-cli"), "antigravity");
assert.equal(canonicalOarBrandId("droid"), "factory");
assert.equal(canonicalOarBrandId("unknown-custom"), null);

const codexDark = resolveOarRuntimeBrand("codex-cli", "dark");
assert.ok(codexDark);
assert.equal(codexDark.id, "codex");
assert.equal(codexDark.name, "Codex");
assert.ok(codexDark.icon?.startsWith("data:image/svg+xml,"));

// 2) Declarative OAR runtime config forms resolve cleanly.
const forms = listOarRuntimeConfigForms();
assert.ok(typeof forms === "object" && forms !== null);
for (const key of Object.keys(forms)) {
  assert.ok(getOarRuntimeConfigForm(key) !== null);
}

// 3) Pure @botiverse/oar/observe fold reduces RawEvent[] cleanly in browser-safe code.
const records: RawEvent[] = [
  {
    sessionId: "sess-ui-1",
    agentPath: [],
    seq: 0,
    receivedAt: 1_700_000_000_000,
    kind: "frame",
    body: {
      type: "scripted/turn",
      native: {},
      events: [
        { kind: "turn_active" },
        { kind: "text_delta", text: "All tests passed." },
        { kind: "turn_ended", outcome: { kind: "completed" } },
      ],
    },
  },
];
const snapshot = reduceOarRecordsToView("sess-ui-1", records, "codex");
assert.equal(snapshot.view.rootSessionId, "sess-ui-1");
assert.equal(snapshot.status.kind, "idle");
assert.ok(snapshot.view.messages.length >= 1);

const action = classifyTool("claude", "Read", '{"file_path":"README.md"}');
assert.equal(action.kind, "read_file");
assert.equal(action.detail, "README.md");
assert.ok(toolActionLabel(action.kind, "done").length > 0);

// 4) Failure advice formatting preserves OAR recovery semantics.
const formatted = formatOarTurnFailure(
  {
    kind: "failed",
    failure: "rate_limited",
    reason: "429 too many requests",
    status: 429,
  },
  "Codex",
);
assert.ok(formatted.text.length > 0);
assert.equal(formatted.advice.retry, "now");
assert.equal(formatted.advice.userAction, false);

console.log("Dashboard OAR observe/brands/forms smoke passed");
