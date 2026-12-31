import {createHash} from "node:crypto";
import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {compactTodoContextSource, encodeContextDelivery, fileNavigationPaths, prepareContextDelivery,
  restoreContextDelivery} from "../../loopx/control_plane/quota/context_delivery.ts";
import {initialContextReadPointers, prepareProgressiveContextDelivery} from "../../loopx/control_plane/quota/progressive_context.ts";
import {evaluateTurnEnvelope} from "../../loopx/control_plane/quota/turn_envelope.ts";
import {NATIVE_CONTEXT_BASIS, updateNativeContextLifecycle} from "../../loopx/control_plane/quota/native_context_lifecycle.ts";

test("only the provider-qualified native replay can retain a complete resume baseline", () => {
  const state = {session_id: "native", cwd: "/workspace", context_epoch: "original",
    candidate: {basis: "native_hook_assumption", capture_bytes_verified: true}};
  const event = {hook_event_name: "SessionStart", source: "resume", session_id: "native", cwd: "/workspace"};
  const request = {state, event, new_epoch: "replacement", resume_verified: true};
  assert.deepEqual(updateNativeContextLifecycle(request), state);
  for (const invalid of [
    {...request, resume_verified: false},
    {...request, event: {...event, resume_verified: true}, resume_verified: false},
    {...request, state: {...state, pending: {}}},
    {...request, state: {...state, candidate: {...state.candidate, capture_bytes_verified: false}}},
    {...request, event: {...event, source: "compact"}},
    {...request, event: {...event, cwd: "/different"}},
  ]) {
    const result = updateNativeContextLifecycle(invalid);
    assert.equal(result.context_epoch, "replacement");
    assert.equal(result.candidate, undefined);
  }
  assert.equal(state.context_epoch, "original");
});

test("native lifecycle returns only changed fields when the journal caller requests edits", () => {
  const state = {session_id: "native", cwd: "/workspace", context_epoch: "initial",
    recovery: {target: {context_epoch: "initial"}, path: "capture.json"}, pending: {read_sections: {"/budget": "digest"}}};
  const request = {operation: "native_context_lifecycle", state, new_epoch: "next",
    event: {hook_event_name: "PreCompact", session_id: "native", cwd: "/workspace"}};
  const {pending, ...retained} = state;
  assert.deepEqual(evaluateTurnEnvelope(request), {...retained, context_epoch: "next"});
  const edits = evaluateTurnEnvelope({...request, source_edits: true});
  assert.deepEqual(edits, {changes: [
    {path: ["pending"], remove: true},
    {path: ["context_epoch"], value: "next"},
  ]});
  assert.deepEqual(state.pending, pending);
  assert.deepEqual(evaluateTurnEnvelope({...request, source_edits: true,
    event: {...request.event, hook_event_name: "Stop"}}), {changes: []});
});

test("warm progressive edits copy only numbers present in the captured input", () => {
  const goalBody = "Keep the original requirements, recorded evidence and stop conditions. ".repeat(180);
  const original = {goal_id: "goal", goalBody, live_count: 7};
  const initial = {...original, live_count: 6, outcome_requirements_index: {revision: 1, goalBody}};
  const view = {...original, outcome_requirements_index: {revision: 2, goalBody}};
  const source = {scope, capture_id: "next", surface: "quota_packet", context: original,
    native_projection: {path: "decision.json", sha256: "c".repeat(64)}};
  const baseline = prepareContextDelivery({...source, capture_id: "previous", context: initial});
  const request = {...source, baseline, source_edits: true,
    continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}};
  const plan = {staged_context: view, deferred: [], instructions: []};
  const {changes} = prepareProgressiveContextDelivery(request, [], [], plan) as {
    changes: {path: (string | number)[]; from?: (string | number)[]; value?: unknown; remove?: true}[];
  };
  const at = (root: unknown, path: (string | number)[]) => path.reduce<unknown>((node, key) => {
    assert.ok(node !== null && typeof node === "object" && Object.hasOwn(node, key), `Missing field ${path.join(".")}`);
    return (node as Record<string | number, unknown>)[key];
  }, root);
  const wire: JsonObject = structuredClone(request);
  for (const edit of changes) {
    const parent = at(wire, edit.path.slice(0, -1)) as Record<string | number, unknown>;
    const key = edit.path.at(-1)!;
    if (edit.remove) delete parent[key];
    else parent[key] = structuredClone(edit.from ? at(request, edit.from) : edit.value);
  }
  const delta = wire.delivery as JsonObject;
  assert.equal(delta.mode, "delta");
  assert.ok(changes.some(edit => edit.path[0] === "delivery" && edit.from?.join(".") === "context.live_count"));
  const current = prepareContextDelivery({...source, context: wire.context});
  const restored = restoreContextDelivery({delivery: delta, baseline, current});
  assert.equal(restored.mode, "delta");
  assert.deepEqual(restored.context, {...view, context_details: {path: "decision.json", sha256: "c".repeat(64)}});
});

test("a tool workdir can report an exact selected read without changing the native workspace", () => {
  const sourceDigest = "a".repeat(64), viewDigest = "b".repeat(64);
  const state = {session_id: "native", cwd: "/host", context_epoch: "original",
    source_recovery: {sha256: sourceDigest},
    recovery: {sha256: sourceDigest, total_bytes: 2, target: {context_epoch: "original"}}};
  const event = {hook_event_name: "PostToolUse", session_id: "native", cwd: "/tool"};
  const selected = {schema_version: "context_capture_page_v1", ok: true, sha256: viewDigest,
    source_sha256: sourceDigest, total_bytes: 2, offset: 0, eof: true, next_offset: null, content: "{}",
    read_sections: {"/source/body": "observed"}};
  const request = {state, event, new_epoch: "replacement", pages: [selected], pages_verified: true};
  assert.deepEqual(updateNativeContextLifecycle(request), {...state,
    consumed_pointers: {"/source/body": "observed"}, confirmed_read_sections: ["/source/body"], section_reads: {}});
  const full = {schema_version: selected.schema_version, ok: true, sha256: sourceDigest,
    total_bytes: 2, offset: 0, eof: true, next_offset: null, content: "{}"};
  for (const rejected of [
    {...request, pages_verified: false},
    {...request, event: {...event, session_id: "foreign"}},
    {...request, event: {...event, agent_id: "child"}},
    {...request, event: {...event, hook_event_name: "PostCompact"}},
    {...request, pages: [{...selected, source_sha256: "c".repeat(64)}]},
    {...request, pages: [full]},
    {...request, pages: [{...full, ok: false}]},
  ]) {
    assert.deepEqual(updateNativeContextLifecycle(rejected), state);
  }
});

test("replacements and sparse edits own their values without mutating either capture", () => {
  const original = {registry: {body: "Retain every original requirement. ".repeat(400), changed: {value: 1}},
    current_control: {labels: ["original"]}};
  const current = {...structuredClone(original), current_control: {labels: ["current"]}};
  current.registry.changed.value = 2;
  const before = structuredClone(original), after = structuredClone(current);
  const initial = prepareContextDelivery({context: original, scope, capture_id: "original", surface: "quota_packet"});
  const args = {context: current, scope, capture_id: "current", surface: "quota_packet"};
  const delta = prepareContextDelivery({...args, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.equal(delta.mode, "delta");
  assert.deepEqual(inline(delta, ["current_control"]), {labels: ["current"]});
  const restored = restoreContextDelivery({delivery: delta, baseline: initial, current: prepareContextDelivery(args)});
  assert.deepEqual(restored.context, after);
  // Publication must detach both a forced whole value and a sparse replacement.
  (inline(delta, ["current_control"]) as {labels: string[]}).labels.push("wire-only");
  (restored.context as typeof current).registry.changed.value = 3;
  assert.deepEqual(original, before);
  assert.deepEqual(initial.context, before);
  assert.deepEqual(current, after);
});

const scope = {goal_id: "goal", agent_id: "agent", session_id: "session", context_epoch: "epoch-1"};
const long = "Keep the original acceptance and stop before publication. ".repeat(400);
function context(): JsonObject {
  return {complete: true, instruction: "Read requirements before work.", sources: [
    {source: "goal_state", command: "read-goal", content: {state_file: "goal.md", revision: "revision-a",
      excluded_todo_regions: [{role: "agent", start_line: 4, end_line: 6, revision: "tasks-a"}], text: long}},
    {source: "selected_todo", command: "read-task", content: {ok: true, matched: true,
      authority_read: {provider_revision: "a"}, todo: {todo_id: "todo_work", text: long,
        note: "Keep the validation evidence.", status: "open", claimed_by: "agent"}}},
    {source: "goal_acceptance", content: {provider_revision: "a", goal_acceptance_contract: {
      outcome_requirements: {revision: 1, outcomes: [{id: "outcome-a", objective: long,
        requirements: [{id: "r1", description: long, status: "unproven", agent_review: {note: "No evidence yet."}}]}]}}}},
    {kind: "unknown_source", content: {large_mixed_control: long}},
  ]};
}
const source = (value: JsonObject, index: number): JsonObject => (value.sources as JsonObject[])[index].content as JsonObject;
const full = (value: JsonObject, capture_id = "capture-1", extraScope = scope): JsonObject =>
  prepareContextDelivery({context: value, scope: extraScope, capture_id});
function warm(value: JsonObject, baseline: JsonObject): JsonObject {
  return prepareContextDelivery({context: value, scope, capture_id: "capture-2", baseline,
    retained: {complete: true, target: baseline.target}});
}
const recover = (delivery: JsonObject, baseline: JsonObject, value: JsonObject): JsonObject =>
  restoreContextDelivery({delivery, baseline, current: full(value, "capture-2")});

test("candidate requirements reuse exact retained text while eligibility remains current", () => {
  const row = (id: string) => ({schema_version: "todo_item_v0", todo_id: id,
    text: `Complete ${id}; preserve the tail condition. `.repeat(120),
    title: `Full objective for ${id}. `.repeat(80), note: "Evidence is not acceptance. ".repeat(80),
    content_revision: "revision-a", status: "open", claimed_by: "agent",
    required_capabilities: ["shell"], missing_capabilities: [], capability_action: "run",
    unknown_control: {stop: false}, handoff_note: {intent: "implement", evidence_refs: ["evidence:a"]}});
  const original = {capability_gate: {schema_version: "capability_gate_v0", action: "run",
    runnable_candidates: [row("one"), row("two")], blocked_candidates: [row("blocked")],
    resolution_bindings: [{capability: "shell", owner: "user", blocked_todo_ids: ["blocked"]}]}};
  const saved = structuredClone(original);
  const args = {scope, surface: "quota_packet", capture_id: "current"};
  const baseline = prepareContextDelivery({...args, context: original, capture_id: "base"});
  assert.deepEqual(baseline.context, original); // Cold still contains every candidate and full body.
  const project = (context: JsonObject, extra = {}) => prepareContextDelivery({...args, context,
    baseline, retained: {complete: true, target: baseline.target}, ...extra});
  const delta = project(original);
  assert.equal(delta.mode, "delta");
  for (const lane of ["runnable_candidates", "blocked_candidates"] as const) {
    for (const [i, candidate] of original.capability_gate[lane].entries()) {
      for (const [key, value] of Object.entries(candidate)) {
        const visible = inline(delta, ["capability_gate", lane, i, key]);
        if (["text", "title", "note"].includes(key)) assert.equal(visible, undefined);
        else assert.deepEqual(visible, value);
      }
    }
  }
  assert.deepEqual(inline(delta, ["capability_gate", "resolution_bindings"]), original.capability_gate.resolution_bindings);
  assert.ok(JSON.stringify(delta).length < JSON.stringify(baseline).length / 2);
  const changed = structuredClone(original);
  changed.capability_gate.action = "ask_owner";
  changed.capability_gate.runnable_candidates[0].text += "New final condition: do not execute.";
  changed.capability_gate.runnable_candidates[0].claimed_by = "peer";
  changed.capability_gate.runnable_candidates[0].unknown_control.stop = true;
  const moved = structuredClone(original);
  moved.capability_gate.blocked_candidates.push(moved.capability_gate.runnable_candidates.shift()!);
  moved.capability_gate.runnable_candidates.reverse();
  const removed = structuredClone(original); removed.capability_gate.runnable_candidates = [];
  for (const current of [original, changed, moved, removed]) {
    const delivery = project(current), full = prepareContextDelivery({...args, context: current});
    assert.deepEqual(restoreContextDelivery({delivery, baseline, current: full}).context, current);
  }
  assert.equal(inline(project(changed), ["capability_gate", "action"]), "ask_owner");
  assert.equal(inline(project(changed), ["capability_gate", "runnable_candidates", 0, "text"]),
    changed.capability_gate.runnable_candidates[0].text);
  for (const retention of [undefined, {complete: false, target: baseline.target}])
    assert.deepEqual(project(original, {retained: retention}).context, original);
  assert.equal(project(original, {scope: {...scope, context_epoch: "after-compaction"}}).mode, "full");
  // Unknown or ambiguous identity cannot authorize reuse of a candidate body.
  const unknownGate = structuredClone(original); unknownGate.capability_gate.schema_version = "future";
  const unknownRow = structuredClone(original); unknownRow.capability_gate.runnable_candidates[0].schema_version = "future";
  const duplicate = structuredClone(original); duplicate.capability_gate.runnable_candidates[1].todo_id = "one";
  const malformed = structuredClone(original) as JsonObject;
  ((malformed.capability_gate as JsonObject).runnable_candidates as JsonObject[])[0].text = {stop: true};
  for (const current of [unknownGate, unknownRow, duplicate, malformed]) {
    const gate = current.capability_gate as JsonObject, first = (gate.runnable_candidates as JsonObject[])[0];
    const delivery = project(current);
    const visible = delivery.mode === "full" ? (delivery.context as JsonObject).capability_gate
      : {runnable_candidates: [{text: inline(delivery, ["capability_gate", "runnable_candidates", 0, "text"])}]};
    assert.deepEqual(((visible as JsonObject).runnable_candidates as JsonObject[])[0].text, first.text);
  }
  assert.deepEqual(original, saved);
});

test("scoped preferences reuse complete prose while every current lifecycle fact stays inline", () => {
  const preferences = {ok: true, status: "read", current: {schema_version: "agent_preferences_v1",
    revision: "revision-a", authority: "advisory_only",
    instructions: "Read the current scoped view; preferences never grant authority. ".repeat(15),
    items: Array.from({length: 8}, (_, i) => ({key: `preference-${i}`, state: "active",
      statement: "Keep the explicitly requested review constraint. ".repeat(20),
      source_kind: "user_instruction", source_ref: "owner:explicit-message",
      source_quote: "Keep my explicit instruction and its original scope. ".repeat(20),
      operation_id: `remember-${i}`, supersedes_operation_id: null,
      recorded_at: "2030-01-01T00:00:00Z", expires_at: "2030-01-02T00:00:00Z",
      unknown_control: {must_read: true}}))}};
  const work = {complete: true, sources: [{source: "turn_start_capability_hook",
    hook_id: "semantic_preference.agent_context", capability_id: "semantic-preference", kind: "agent_preferences",
    command: "read-current-preferences", content: preferences}]};
  for (const surface of ["work_context", "quota_packet", "turn_envelope"]) {
    const wrap = (value: unknown): JsonObject => surface === "quota_packet"
      ? {interaction_contract: {agent_channel: {work_context: value}}}
      : surface === "turn_envelope" ? {work_context: value} : value as JsonObject;
    const root = surface === "quota_packet" ? ["interaction_contract", "agent_channel", "work_context"]
      : surface === "turn_envelope" ? ["work_context"] : [];
    const path = [...root, "sources", 0, "content", "current"];
    const original = wrap(work), saved = structuredClone(original);
    const baseline = prepareContextDelivery({context: original, scope, capture_id: "a", surface});
    assert.deepEqual(baseline.context, original); // No producer or cold representation change.
    const request = {context: original, scope, capture_id: "b", surface};
    const delta = prepareContextDelivery({...request, baseline, retained: {complete: true, target: baseline.target}});
    assert.equal(delta.mode, "delta");
    assert.ok(JSON.stringify(delta).length < JSON.stringify(baseline).length / 2);
    for (const key of ["schema_version", "revision", "authority"])
      assert.deepEqual(inline(delta, [...path, key]), preferences.current[key as keyof typeof preferences.current]);
    for (const [i, item] of preferences.current.items.entries()) {
      for (const key of ["key", "state", "expires_at", "operation_id", "supersedes_operation_id", "recorded_at", "unknown_control"])
        assert.deepEqual(inline(delta, [...path, "items", i, key]), item[key as keyof typeof item]);
      for (const key of ["statement", "source_ref", "source_quote"])
        assert.equal(inline(delta, [...path, "items", i, key]), undefined);
    }
    assert.equal(inline(delta, [...path, "instructions"]), undefined);
    const changed = structuredClone(work);
    changed.sources[0].content.current.revision = "revision-b";
    changed.sources[0].content.current.items[0].statement = "Use the corrected constraint.";
    changed.sources[0].content.current.items[0].source_quote = "The owner corrected the earlier instruction.";
    const cases: JsonObject[] = [changed];
    for (const state of ["retired", "expired"]) {
      // Expiry can change the current view without a journal revision change.
      const next = structuredClone(work) as JsonObject;
      const current = source(next, 0).current as JsonObject;
      (current.items as JsonObject[])[0] = {...(current.items as JsonObject[])[0], state, statement: null};
      cases.push(next);
    }
    const reordered = structuredClone(work); reordered.sources[0].content.current.items.reverse(); cases.push(reordered);
    const removed = structuredClone(work); removed.sources[0].content.current.items.splice(2, 1); cases.push(removed);
    const empty = structuredClone(work); empty.sources[0].content.current.items = []; cases.push(empty);
    for (const next of cases) {
      const args = {...request, context: wrap(next)};
      const wire = prepareContextDelivery({...args, baseline, retained: {complete: true, target: baseline.target}});
      const capture = prepareContextDelivery(args);
      assert.deepEqual(restoreContextDelivery({delivery: wire, baseline, current: capture}).context, wrap(next));
      if (wire.mode === "delta") {
        const view = source(next, 0).current as typeof preferences.current;
        assert.equal(inline(wire, [...path, "revision"]), view.revision);
        if (view.items.length) assert.equal(inline(wire, [...path, "items", 0, "state"]), view.items[0].state);
        else assert.deepEqual(inline(wire, [...path, "items"]), []);
      }
    }
    for (const field of ["goal_id", "agent_id", "context_epoch"]) {
      assert.equal(prepareContextDelivery({...request, scope: {...scope, [field]: "different"}, baseline,
        retained: {complete: true, target: baseline.target}}).mode, "full");
    }
    for (const field of ["hook_id", "capability_id", "kind"]) {
      const unknown = structuredClone(work); (unknown.sources[0] as JsonObject)[field] = "unknown";
      const wire = prepareContextDelivery({...request, context: wrap(unknown), baseline,
        retained: {complete: true, target: baseline.target}});
      assert.equal(wire.mode, "full");
    }
    for (const content of [{...preferences, ok: false}, {...preferences, status: "unavailable"},
      {...preferences, goal_id: "other-goal"}, {...preferences, agent_id: "other-agent"},
      {...preferences, current: {...preferences.current, schema_version: "unknown"}},
      {...preferences, current: {...preferences.current, authority: "execution_grant"}},
      {...preferences, current: {...preferences.current, items: [preferences.current.items[0], preferences.current.items[0]]}}]) {
      const failed = structuredClone(work); failed.sources[0].content = content;
      const wire = prepareContextDelivery({...request, context: wrap(failed), baseline,
        retained: {complete: true, target: baseline.target}});
      assert.equal(wire.mode, "full");
    }
    assert.deepEqual(original, saved);
  }
});

// Read an inline value from the wire, without borrowing any baseline content.
// Tests use this independent walker to verify controls really reach each input.
function inline(delivery: JsonObject, path: (string | number)[]): unknown {
  let node = delivery.changes as JsonObject;
  for (let i = 0; ; i++) {
    // An overlay's inherited body is unavailable to this literal-only reader.
    // Inspect only its current edit when checking fresh control delivery.
    if (node?.from && node.edit) node = node.edit as JsonObject;
    if (!node) return undefined;
    if (Object.hasOwn(node, "value")) {
      let value = node.value;
      for (const key of path.slice(i)) value = (value as JsonObject)?.[key];
      return value;
    }
    if (i === path.length) return undefined;
    if (Object.hasOwn((node.values ?? {}) as JsonObject, path[i])) {
      let value = (node.values as Record<string | number, unknown>)[path[i]];
      for (const key of path.slice(i + 1)) value = (value as JsonObject)?.[key];
      return value;
    }
    node = ((node.changed ?? node.items) as Record<string | number, JsonObject>)?.[path[i]];
  }
}

test("complete original Goal text reuses the same integrity witness as Host dispatch", () => {
  const goal = {state_file: "goal.md", text: long, full_source: true,
    revision: `sha256:${createHash("sha256").update(long, "utf8").digest("hex")}`};
  const value = {complete: true, sources: [{source: "goal_state", content: goal}]};
  const baseline = full(value);
  const delta = warm(value, baseline);
  assert.equal(delta.mode, "delta");
  assert.ok(!JSON.stringify(delta.changes).includes(long), "A verified complete Goal is already in the retained input");
  assert.equal(inline(delta, ["sources", 0, "content", "full_source"]), true);
  assert.equal(inline(delta, ["sources", 0, "content", "revision"]), goal.revision);
  assert.deepEqual(recover(delta, baseline, value).context, value);
  for (const changed of [
    {...goal, text: long + "Corrected final stop."},
    {...goal, revision: `sha256:${"a".repeat(64)}`},
    {...goal, read_complete: false}, {...goal, full_source: false},
  ]) {
    const current = {complete: true, sources: [{source: "goal_state", content: changed}]};
    const wire = warm(current, baseline);
    const text = wire.mode === "full"
      ? ((wire.context as JsonObject).sources as JsonObject[])[0].content as JsonObject
      : {text: inline(wire, ["sources", 0, "content", "text"])};
    assert.equal(text.text, changed.text);
    assert.deepEqual(recover(wire, baseline, current).context, current);
  }
  const corrected = {...goal, text: long + "Corrected final stop."};
  corrected.revision = `sha256:${createHash("sha256").update(corrected.text, "utf8").digest("hex")}`;
  const current = {complete: true, sources: [{source: "goal_state", content: corrected}]};
  assert.deepEqual(recover(warm(current, baseline), baseline, current).context, current);
});

test("full first; unsupported or uncertain retention never becomes an Agent gate", () => {
  const original = context(), saved = structuredClone(original), baseline = full(original);
  assert.equal(baseline.mode, "full");
  assert.deepEqual(baseline.context, original);
  for (const retained of [undefined, {complete: false, target: baseline.target}, {complete: true, target: {}}]) {
    const result = prepareContextDelivery({context: original, scope, capture_id: "capture-2", baseline, retained});
    assert.equal(result.mode, "full");
    assert.deepEqual(result.context, original);
  }
  assert.deepEqual(original, saved);
});

test("fresh control with exact warm bodies; changed source revisions do not resend requirements", () => {
  const original = context(), baseline = full(original), current = structuredClone(original);
  source(current, 0).revision = "revision-b";
  source(current, 1).authority_read = {provider_revision: "b"};
  (source(current, 1).todo as JsonObject).claimed_by = "different-agent";
  const requirements = (((source(current, 2).goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).outcomes as JsonObject[])[0].requirements as JsonObject[];
  requirements[0].status = "failed";
  requirements[0].agent_review = {note: "New failure invalidates the earlier plan."};
  const result = warm(current, baseline);
  assert.equal(result.mode, "delta");
  assert.equal(inline(result, ["sources", 0, "content", "revision"]), "revision-b");
  assert.equal(inline(result, ["sources", 1, "content", "todo", "claimed_by"]), "different-agent");
  assert.equal(inline(result, ["sources", 3, "content", "large_mixed_control"]), long);
  assert.deepEqual(recover(result, baseline, current).context, current);
  assert.ok(JSON.stringify(result).length < JSON.stringify(full(current)).length / 2);
  assert.deepEqual(baseline.context, original);
});

test("cumulative acceptance evidence reuses exact history while current judgments stay inline on every surface", () => {
  const evidence = "artifact:validation/" + "evidence-segment/".repeat(80);
  const outcome = {id: "result", objective: "Preserve the original goal.", revision: 1,
    sources: [{ref: "owner:original-" + "source-segment-".repeat(6), summary: long,
      unknown_source_control: {must_read: true}, unknown_empty_control: {}},
      {ref: "owner:second", summary: "A second source."}],
    requirements: Array.from({length: 12}, (_, i) => ({id: `r${i}`, description: "Verify the result.",
      status: "unverified", planning_satisfied: false,
      agent_review: {id: `r${i}`, conclusion: "uncertain", basis_current: false,
        independently_verified: false, note: long, evidence_refs: [evidence + i], unknown_review_control: true}}))};
  const work = {complete: true, sources: [{source: "goal_acceptance", content: {ok: true,
    provider_revision: "current", goal_acceptance_contract: {outcome_requirements: {revision: 1, outcomes: [outcome]}}}}]};
  for (const surface of ["work_context", "quota_packet", "turn_envelope"]) {
    const prefix = surface === "quota_packet" ? ["interaction_contract", "agent_channel", "work_context"]
      : surface === "turn_envelope" ? ["work_context"] : [];
    const wrap = (value: unknown): JsonObject => surface === "quota_packet"
      ? {interaction_contract: {agent_channel: {work_context: value}}}
      : surface === "turn_envelope" ? {work_context: value} : value as JsonObject;
    const original = wrap(work), baseline = prepareContextDelivery({context: original, scope, capture_id: "a", surface});
    const current = structuredClone(work), updated = current.sources[0].content.goal_acceptance_contract.outcome_requirements;
    updated.revision = 2;
    updated.outcomes[0].requirements[0].agent_review.conclusion = "unmet";
    const args = {context: wrap(current), scope, capture_id: "b", surface};
    const delta = prepareContextDelivery({...args, baseline, retained: {complete: true, target: baseline.target}});
    assert.equal(delta.mode, "delta");
    assert.ok(JSON.stringify(delta).length < JSON.stringify(original).length / 8);
    const root = [...prefix, "sources", 0, "content", "goal_acceptance_contract", "outcome_requirements"];
    assert.equal(inline(delta, [...root, "revision"]), 2);
    const row = [...root, "outcomes", 0, "requirements", 0];
    for (const [field, expected] of Object.entries(updated.outcomes[0].requirements[0].agent_review))
      if (!["note", "evidence_refs"].includes(field)) assert.deepEqual(inline(delta, [...row, "agent_review", field]), expected);
    assert.equal(inline(delta, [...row, "status"]), "unverified");
    assert.equal(inline(delta, [...row, "planning_satisfied"]), false);
    assert.deepEqual(inline(delta, [...root, "outcomes", 0, "sources", 0, "unknown_source_control"]), {must_read: true});
    assert.deepEqual(inline(delta, [...root, "outcomes", 0, "sources", 0, "unknown_empty_control"]), {});
    assert.equal(inline(delta, [...root, "outcomes", 0, "sources", 0, "ref"]), undefined);
    assert.equal(inline(delta, [...root, "outcomes", 0, "sources", 1, "ref"]), undefined);
    assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current: prepareContextDelivery(args)}).context, wrap(current));
    assert.deepEqual(baseline.context, original);
    // Changed, reordered, removed and empty evidence never inherit an old claim.
    updated.outcomes[0].sources[0].summary = "A new owner correction.";
    updated.outcomes[0].sources[0].ref = "owner:corrected";
    updated.outcomes[0].sources.reverse();
    updated.outcomes[0].requirements.reverse();
    updated.outcomes[0].requirements[0].agent_review.note = "";
    updated.outcomes[0].requirements[0].agent_review.evidence_refs = ["artifact:new"];
    updated.outcomes[0].requirements[1].agent_review.evidence_refs = [];
    delete (updated.outcomes[0].requirements[2].agent_review as JsonObject).note;
    const edited = {...args, context: wrap(current)};
    const next = prepareContextDelivery({...edited, baseline, retained: {complete: true, target: baseline.target}});
    assert.deepEqual(restoreContextDelivery({delivery: next, baseline, current: prepareContextDelivery(edited)}).context, wrap(current));
    for (const sources of [updated.outcomes[0].sources.slice(0, 1), [],
      [{ref: {unknown_authority: "Do not reuse this control record."}, summary: long}]]) {
      const changed = structuredClone(current) as JsonObject;
      const outcomes = ((source(changed, 0).goal_acceptance_contract as JsonObject)
        .outcome_requirements as JsonObject).outcomes as JsonObject[];
      outcomes[0].sources = sources;
      const args = {context: wrap(changed), scope, capture_id: "changed", surface};
      const delta = prepareContextDelivery({...args, baseline, retained: {complete: true, target: baseline.target}});
      assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current: prepareContextDelivery(args)}).context, wrap(changed));
      if (sources.length && typeof sources[0].ref !== "string")
        assert.deepEqual(inline(delta, [...root, "outcomes", 0, "sources", 0, "ref"]), sources[0].ref);
    }
  }
  // An unavailable source is not historical evidence eligible for omission.
  const unavailable = structuredClone(work) as JsonObject;
  ((unavailable.sources as JsonObject[])[0].content as JsonObject).read_complete = false;
  const initial = full(work), delta = warm(unavailable, initial);
  const result = delta.mode === "full" ? delta.context : recover(delta, initial, unavailable).context;
  assert.deepEqual(result, unavailable);
  if (delta.mode === "delta") assert.equal(inline(delta, ["sources", 0, "content", "goal_acceptance_contract",
    "outcome_requirements", "outcomes", 0, "requirements", 0, "agent_review", "note"]), long);
});

test("relocated reusable strings reference the exact base while current controls stay inline", () => {
  const original = {registry: {authoring: long}, current_control: {instruction: long}};
  const current = {registry: {attachment: {guidance: long}}, current_control: {instruction: long}};
  const initial = prepareContextDelivery({context: original, scope, capture_id: "before", surface: "quota_packet"});
  const args = {context: current, scope, capture_id: "after", surface: "quota_packet"};
  const delta = prepareContextDelivery({...args, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.equal(delta.mode, "delta");
  const tree = delta.changes as {changed: {registry: {changed: {attachment: {changed: {guidance: unknown}}}}}};
  assert.deepEqual(tree.changed.registry.changed.attachment.changed.guidance, {from: ["registry", "authoring"]});
  assert.deepEqual(inline(delta, ["current_control"]), current.current_control);
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline: initial,
    current: prepareContextDelivery(args)}).context, current);
  assert.deepEqual(initial.context, original);
  assert.deepEqual(prepareContextDelivery(args).context, current); // cold delivery remains literal

  // References never read the patch being applied, inherited properties, or a
  // different string. Any damaged reference recovers this exact current capture.
  for (const reference of [["registry", "missing"], ["constructor", "name"], [], ["current_control"], ["registry", -1], "registry.authoring"]) {
    const damaged = structuredClone(delta);
    const node = (damaged.changes as typeof tree).changed.registry.changed.attachment.changed;
    node.guidance = {from: reference};
    const restored = restoreContextDelivery({delivery: damaged, baseline: initial, current: prepareContextDelivery(args)});
    assert.equal(restored.mode, "full");
    assert.deepEqual(restored.context, current);
  }
});

test("new reusable arrays can relocate exact strings without copying current edits", () => {
  const original = {registry: {text: long, other: long + " old"}};
  const current = {registry: {items: [long + " old", long, long + " new"]}};
  const initial = prepareContextDelivery({context: original, scope, capture_id: "before", surface: "quota_packet"});
  const args = {context: current, scope, capture_id: "after", surface: "quota_packet"};
  const delta = prepareContextDelivery({...args, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.equal(delta.mode, "delta");
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline: initial,
    current: prepareContextDelivery(args)}).context, current);
  const wire = JSON.stringify(delta.changes);
  assert.match(wire, /"from"/);
  assert.match(wire, / new/); // changed requirements are literal, never fuzzy matches
  assert.ok(wire.length < JSON.stringify(current).length / 2);
});

test("relocated immutable records reuse complete subtrees without hiding fresh descendants", () => {
  const records = Array.from({length: 48}, (_, i) => ({id: `r${i}`,
    evidence: [`artifact:original-${i}`, `artifact:validation-${i}`],
    details: {accepted: false, attempts: [i, i + 1]}}));
  const original = {registry: {records, object: {records}}, current_control: {records}};
  const current = {registry: {moved: {records, object: {records}}}, current_control: {records}};
  const initial = prepareContextDelivery({context: original, scope, capture_id: "before", surface: "quota_packet"});
  const args = {context: current, scope, capture_id: "after", surface: "quota_packet"};
  const delta = prepareContextDelivery({...args, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.equal(delta.mode, "delta");
  // A relocated array of short, typed records must not retransmit every record.
  const tree = (delta.changes as JsonObject).changed as JsonObject;
  assert.ok(Buffer.byteLength(JSON.stringify(tree.registry)) < 600);
  assert.deepEqual(inline(delta, ["current_control"]), current.current_control);
  const restored = restoreContextDelivery({delivery: delta, baseline: initial, current: prepareContextDelivery(args)});
  assert.deepEqual(restored.context, current);
  ((restored.context as typeof current).registry.moved.records[0].details).accepted = true;
  assert.equal(original.registry.records[0].details.accepted, false);
  assert.equal(current.registry.moved.records[0].details.accepted, false);

  const changed = structuredClone(current);
  changed.registry.moved.records.reverse();
  changed.registry.moved.records[0].details.accepted = true;
  changed.registry.moved.records[1].evidence = [];
  const edited = {...args, context: changed};
  const next = prepareContextDelivery({...edited, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.deepEqual(restoreContextDelivery({delivery: next, baseline: initial,
    current: prepareContextDelivery(edited)}).context, changed);

  // Reuse cannot swallow a known fresh control nested in an otherwise equal
  // container. Existing acceptance/current-review assertions cover every surface.
  const horizon = {core_goal: {objective: long, acceptance_contract: {records}}};
  const first = prepareContextDelivery({context: {planning_horizon: horizon}, scope,
    capture_id: "horizon-before", surface: "quota_packet"});
  const request = {context: {planning_horizon: structuredClone(horizon)}, scope,
    capture_id: "horizon-after", surface: "quota_packet"};
  const second = prepareContextDelivery({...request, baseline: first, retained: {complete: true, target: first.target}});
  assert.equal(second.mode, "delta");
  assert.equal(inline(second, ["planning_horizon", "core_goal", "objective"]), long);
  assert.deepEqual(restoreContextDelivery({delivery: second, baseline: first,
    current: prepareContextDelivery(request)}).context, request.context);
});

test("relocated evidence overlays keep current controls literal without repeating reference paths", () => {
  const requirements = Array.from({length: 24}, (_, i) => ({id: `r${i}`,
    description: `Requirement ${i}: ${long}`, status: "unverified", planning_satisfied: false,
    unknown_control: {may_publish: false},
    agent_review: {conclusion: "uncertain", basis_current: false,
      independently_verified: false, note: `Evidence ${i}: ${long}`, evidence_refs: [`artifact:${i}`]}}));
  const acceptance = {outcome_requirements: {revision: 1,
    outcomes: [{id: "outcome", objective: long, requirements}]}};
  const work = {complete: true, sources: [{source: "goal_acceptance", content: {
    provider_revision: "current", goal_acceptance_contract: acceptance}}]};
  // Actual callers relocate acceptance from planning into the admitted source.
  const original = {planning_horizon: {core_goal: {objective: long, acceptance_contract: acceptance}}};
  const current = {interaction_contract: {agent_channel: {work_context: work}}};
  const initial = prepareContextDelivery({context: original, scope, capture_id: "a", surface: "quota_packet"});
  const args = {context: current, scope, capture_id: "b", surface: "quota_packet"};
  const delta = prepareContextDelivery({...args, baseline: initial, retained: {complete: true, target: initial.target}});
  assert.equal(delta.mode, "delta");
  const overlays: JsonObject[] = [];
  const walk = (value: unknown) => {
    if (!value || typeof value !== "object") return;
    const item = value as JsonObject;
    if (item.from && item.edit) overlays.push(item);
    Object.values(item).forEach(walk);
  };
  walk(delta.changes);
  assert.ok(overlays.length > 0, "relocated evidence should share a base with literal current overrides");
  const path = ["interaction_contract", "agent_channel", "work_context", "sources", 0, "content",
    "goal_acceptance_contract", "outcome_requirements"];
  assert.equal(inline(delta, [...path, "revision"]), 1);
  requirements.forEach((row, i) => {
    const prefix = [...path, "outcomes", 0, "requirements", i];
    assert.equal(inline(delta, [...prefix, "status"]), row.status);
    assert.equal(inline(delta, [...prefix, "planning_satisfied"]), row.planning_satisfied);
    assert.equal(inline(delta, [...prefix, "unknown_control", "may_publish"]), false);
    for (const field of ["conclusion", "basis_current", "independently_verified"])
      assert.equal(inline(delta, [...prefix, "agent_review", field]), (row.agent_review as JsonObject)[field]);
  });
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline: initial,
    current: prepareContextDelivery(args)}).context, current);
  assert.deepEqual(initial.context, original);
  // Losing a current override, redirecting the base, or adding a patch-local
  // reference must recover the current original, never revive inherited control.
  for (const mutate of [(item: JsonObject) => { delete item.edit; },
    (item: JsonObject) => { item.from = ["constructor", "prototype"]; },
    (item: JsonObject) => { item.edit = {from: ["changes"]}; }]) {
    const damaged = structuredClone(delta), found: JsonObject[] = [];
    const find = (value: unknown) => {
      if (!value || typeof value !== "object") return;
      const item = value as JsonObject;
      if (item.from && item.edit) found.push(item);
      Object.values(item).forEach(find);
    };
    find(damaged.changes); mutate(found[0]);
    const result = restoreContextDelivery({delivery: damaged, baseline: initial, current: prepareContextDelivery(args)});
    assert.equal(result.mode, "full");
    assert.deepEqual(result.context, current);
  }
});

test("exact-base source and requirement reorders preserve current positions", () => {
  const initial = context();
  const outcomes = ((source(initial, 2).goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).outcomes as JsonObject[];
  (outcomes[0].requirements as JsonObject[]).push({id: "r2", description: "Keep a distinct requirement", status: "unproven"});
  const baseline = full(initial), current = structuredClone(initial);
  const currentOutcomes = ((source(current, 2).goal_acceptance_contract as JsonObject).outcome_requirements as JsonObject).outcomes as JsonObject[];
  (currentOutcomes[0].requirements as JsonObject[]).reverse();
  (current.sources as JsonObject[]).reverse();
  const delta = warm(current, baseline);
  if (delta.mode === "full") {
    assert.equal(delta.reason, "delta_not_smaller");
    assert.deepEqual(delta.context, current);
  } else assert.deepEqual(recover(delta, baseline, current).context, current);
});

test("late constraints, null, empty and removed fields remain distinct", () => {
  for (const value of ["Late constraint: never delete the original source.", "", null, undefined]) {
    const initial = context(), baseline = full(initial), current = structuredClone(initial);
    const task = source(current, 1).todo as JsonObject;
    if (value === undefined) delete task.note;
    else task.note = value;
    const delta = warm(current, baseline);
    assert.equal(delta.mode, "delta");

    const restored = recover(delta, baseline, current);
    assert.equal(restored.mode, "delta");
    assert.deepEqual(restored.context, current);
  }
});

test("unexpected structured values in text-only adapters stay full", () => {
  const initial = context(), baseline = full(initial);
  for (const note of [{stop: true}, ["A", "B"], 42]) {
    const current = structuredClone(initial);
    (source(current, 1).todo as JsonObject).note = note;
    const result = warm(current, baseline);
    assert.equal(result.mode, "full");
    assert.deepEqual(result.context, current);
  }
});

test("scope/epoch/version, corruption, loss and ancestry automatically select full", () => {
  const initial = context(), baseline = full(initial);
  for (const key of ["goal_id", "agent_id", "session_id", "context_epoch", "projection_version"]) {
    const wrong = structuredClone(baseline); (wrong.target as JsonObject)[key] = "other";
    assert.equal(warm(initial, wrong).mode, "full", key);
  }
  const corrupt = structuredClone(baseline); (corrupt.context as JsonObject).instruction = "Changed after ACK";
  assert.equal(warm(initial, corrupt).mode, "full");
  assert.equal(warm(initial, {...baseline, ancestry: 32}).mode, "full");
  const tiny = {complete: true, sources: []};
  assert.equal(warm(tiny, full(tiny)).mode, "full");
  const failed = {...initial, complete: false};
  assert.equal(warm(failed, baseline).mode, "full");
  const duplicate = structuredClone(initial);
  (duplicate.sources as JsonObject[]).push(structuredClone((initial.sources as JsonObject[])[0]));
  assert.equal(warm(duplicate, baseline).mode, "full");
});

test("final assembly race, truncated or out-of-order delta uses same-capture full", () => {
  const initial = context(), baseline = full(initial), current = structuredClone(initial);
  source(current, 0).text = long + "NEW STOP CONDITION";
  const delta = warm(current, baseline), capture = full(current, "capture-2");
  const corruptions = [
    {...delta, changes: null}, {...delta, changes: {removed: ["sources"]}}, {...delta, ancestry: 20},
    {...delta, changes: {items: {"-1": {value: "malformed"}}, length: -1}},
    {...delta, base: {...baseline.target as JsonObject, capture_id: "lost"}},
    {...delta, changes: {value: {complete: true}}},
  ];
  for (const delivery of corruptions) {
    const restored = restoreContextDelivery({delivery, baseline, current: capture});
    assert.equal(restored.mode, "full");
    assert.deepEqual(restored.context, current);
  }
  // Epoch moves after preparation but before the final model request.
  const resetCapture = full(current, "capture-2", {...scope, context_epoch: "epoch-2"});
  const reset = restoreContextDelivery({delivery: delta, baseline, current: resetCapture});
  assert.equal(reset.mode, "full");
  assert.deepEqual(reset.context, current);
  // Missing acknowledgement leaves the previous baseline in place: a later
  // delta referring to another capture cannot advance it retroactively.
  const retained = {...delta, context: current};
  const next = warm(current, retained);
  assert.equal(recover(next, baseline, current).mode, "full");
});

test("cold-source title deduplication retains full body, distinct title and original capture", () => {
  const original = {todo: {text: long, title: long, note: "Keep this note", status: "open"}};
  const result = compactTodoContextSource(original);
  assert.deepEqual(result, {todo: {text: long, note: "Keep this note", status: "open"}});
  assert.equal(original.todo.title, long);
  const distinct = {todo: {...original.todo, title: "A meaningful short title"}};
  assert.strictEqual(compactTodoContextSource(distinct), distinct);
});

test("Todo context keeps live User gates and readback proof for both registered record formats", () => {
  const todos = [{todo_id: "user-stop", text: "Wait for approval before publication.", future_detail: true}];
  const dictionary = ["todo_id", "text", "approval_state"];
  const readback = {
    source_authority: "sqlite_v0", provider_revision: "revision-1",
    decision_read_from_provider: true, legacy_fallback_used: false,
  };
  for (const schema_version of ["loopx_todo_canonical_read_record_v0", "loopx_todo_domain_read_record_v0"]) {
    const metadata = {schema_version, todo_count: 1, records_sha256: "a".repeat(64), future_proof: true};
    const source = {source: "sqlite_v0", todos, authority_read: {...readback,
      todo_read_model: {...metadata, contract_fields: dictionary}}};
    assert.deepEqual(compactTodoContextSource(source),
      {source: "sqlite_v0", todos, authority_read: {...readback, todo_read_model: metadata}});
    assert.deepEqual(source.authority_read.todo_read_model.contract_fields, dictionary);
  }
  for (const todo_read_model of [
    {schema_version: "future_todo_read_model", contract_fields: dictionary},
    {schema_version: "loopx_todo_domain_read_record_v0", contract_fields: ["todo_id", null]},
  ]) {
    const source = {todos, authority_read: {...readback, todo_read_model}};
    assert.strictEqual(compactTodoContextSource(source), source);
  }
});

function evidenceContext(): JsonObject {
  return {complete: true, sources: [{source: "turn_start_capability_hook", kind: "explore_turn_context",
    hook_id: "explore.turn_context", capability_id: "explore", content: {
      ok: true, goal_id: "goal", agent_id: "agent", graph_enabled: true, harness_enabled: true,
      graph: {writeback_results: [{finding_id: "f1", status: "confirmed", summary: long,
        evidence_refs: ["artifact:source"], execution_observation: {scope: "candidate-a"}}],
        measurement_feedback: [{metric: "cost", value: 3, unit: "tokens", input_revision: "input-a"}],
        result_page: {revision: "r1", remaining: 0}, guidance: long,
        unknown_future_gate: {allowed: true}},
      harness: {orchestration_gate: {allowed: true}, selected_branches: [{todo_id: "task-a", status: "open"}],
        guidance: long}, boundary: {starts_agents: false}}}]};
}

test("registered structured evidence is reusable; live gates and unknown fields stay fresh", () => {
  const initial = evidenceContext(), baseline = full(initial), current = structuredClone(initial);
  const graph = source(current, 0).graph as JsonObject, harness = source(current, 0).harness as JsonObject;
  graph.result_page = {revision: "r2", remaining: 1, next_command: "read-next-page"};
  graph.unknown_future_gate = {allowed: false};
  harness.orchestration_gate = {allowed: false, reason: "stop"};
  harness.selected_branches = [];
  const delta = warm(current, baseline);
  assert.equal(delta.mode, "delta");
  assert.equal(inline(delta, ["sources", 0, "content", "graph", "writeback_results"]), undefined);
  assert.equal(inline(delta, ["sources", 0, "content", "graph", "result_page", "revision"]), "r2");
  assert.equal(inline(delta, ["sources", 0, "content", "graph", "unknown_future_gate", "allowed"]), false);
  assert.equal(inline(delta, ["sources", 0, "content", "harness", "orchestration_gate", "allowed"]), false);
  assert.deepEqual(inline(delta, ["sources", 0, "content", "harness", "selected_branches"]), []);
  assert.deepEqual(recover(delta, baseline, current).context, current);
});

test("changed evidence retains exact provenance, null and late refutation", () => {
  const initial = evidenceContext(), baseline = full(initial);
  for (const evidence of [[], null, [{finding_id: "f1", status: "refuted", summary: "A new counterexample.",
    evidence_refs: ["artifact:new-source"], execution_observation: {scope: "candidate-b"}}], undefined]) {
    const current = structuredClone(initial), graph = source(current, 0).graph as JsonObject;
    if (evidence === undefined) delete graph.writeback_results;
    else graph.writeback_results = evidence;
    const delta = warm(current, baseline);
    assert.equal(delta.mode, "delta");

    assert.deepEqual(recover(delta, baseline, current).context, current);
  }
});

test("unknown/failed hook and ambiguous scope never borrow a registered hook's evidence", () => {
  const initial = evidenceContext(), baseline = full(initial);
  for (const field of ["hook_id", "capability_id", "kind"]) {
    const current = structuredClone(initial);
    (current.sources as JsonObject[])[0][field] = "unknown";
    assert.equal(warm(current, baseline).mode, "full");
  }
  const failed = structuredClone(initial); source(failed, 0).ok = false;
  assert.equal(warm(failed, baseline).mode, "full");
  const duplicate = structuredClone(initial);
  (duplicate.sources as JsonObject[]).push(structuredClone((initial.sources as JsonObject[])[0]));
  assert.equal(warm(duplicate, baseline).mode, "full");
  const different = structuredClone(initial); source(different, 0).todo_id = "different-task";
  const delta = warm(different, baseline);
  assert.equal(inline(delta, ["sources", 0, "content", "todo_id"]), "different-task");
  assert.deepEqual(recover(delta, baseline, different).context, different);
});

function packet(): JsonObject {
  return {goal_id: "goal", agent_id: "agent", should_run: true, selected_todo: {todo_id: "todo_work", claimed_by: "agent"},
    goal_boundary: {write_scope: ["src/**"], approval: "pending", stop: "publication"},
    unknown_future_control: {allowed: false}, handoff_readiness: {ready: false},
    automation_liveness: {pause_allowed: false}, autonomous_replan_scope: {owner_agent_ids: ["agent"]}, planning_horizon: {work_items: [{id: "one", body: long}, {id: "two", body: long}]},
    interaction_contract: {mode: "bounded_delivery", user_channel: {notify: "quiet"},
      agent_channel: {delivery_allowed: true, must_attempt: true, work_context: context()},
      cli_channel: {spend_policy: "after_validation", settlement_plan: {identity: {turn: "turn-a"}, ordered_steps: [
        {kind: "validation", owner: "agent", precondition: long, command_template: "validate-a", command_condition: "todo_complete"},
        {kind: "writeback", owner: "agent", precondition: long, command_template: "writeback-a",
          optional_attachments: [{capability_id: "explore", guidance: long, required: false,
            optional_execution_observation_example: {execution_observation: {evidence_refs: "finding"}}}]},
      ]}}}};
}
const packetFull = (value: JsonObject, capture_id = "capture-a", surface = "quota_packet") =>
  prepareContextDelivery({context: value, scope, capture_id, surface});
function packetWarm(value: JsonObject, baseline: JsonObject, surface = "quota_packet") {
  return prepareContextDelivery({context: value, scope, capture_id: "capture-b", surface, baseline,
    retained: {complete: true, target: baseline.target}});
}

test("grouped literals carry current controls without interpreting object data as patch operations", () => {
  const value = {registry: {body: long}, first: null, second: {value: 1, changed: {stop: true}},
    values: {items: [false, 0, ""], removed: ["literal-data"]}, last: "current"};
  const baseline = packetFull(value), delta = packetWarm(value, baseline);
  assert.equal(delta.mode, "delta");
  const literals = (delta.changes as JsonObject).values as JsonObject;
  assert.ok(Object.hasOwn(literals, "first"));
  assert.deepEqual(literals.values, value.values);
  assert.deepEqual(inline(delta, ["second"]), value.second);
  const capture = packetFull(value, "capture-b");
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current: capture}).context, value);
  const forged = structuredClone(delta);
  delete ((forged.changes as JsonObject).values as JsonObject).first;
  assert.equal(restoreContextDelivery({delivery: forged, baseline, current: capture}).mode, "full");
  literals.second = {value: "wire-only"};
  assert.deepEqual(value.second, {value: 1, changed: {stop: true}});
  assert.deepEqual((baseline.context as typeof value).second, value.second);
});

test("a stable acceptance basis can fail, recover and fail again across openings", () => {
  const advice = "repair_prerequisite_gates_before_metric_optimization";
  const contract = ["interaction_contract", "agent_channel", "work_context", "sources", 0,
    "content", "goal_acceptance_contract", "acceptance_tree"];
  const task = (revision: number, failed: boolean, status = "loaded") => ({
    goal_id: "goal", agent_identity: {agent_id: "agent"}, selected_todo: {todo_id: "work"},
    interaction_contract: {schema_version: "loopx_interaction_contract_v0", agent_channel: {work_context: {
      sources: [{source: "goal_acceptance", ordering: "before_work", content: {status,
        goal_acceptance_contract: {acceptance_tree: {
          digest: "same-checks", revision, pending_owner_gate: null, gates: [{history: long}],
          milestone_status: failed ? "blocked_m1_prerequisite" : "ratchet_promoted",
          ...(failed ? {turn_guidance: {recommended_action: advice, failing_gates: [{id: "gate.rows"}]}} : {}),
        }}}}],
    }}},
  });
  const tree = "/" + contract.join("/") + "/";
  const keys = (context: JsonObject) => initialContextReadPointers(context, [])
    .filter(key => key.startsWith(tree)).map(key => key.slice(tree.length)).sort();
  const stable = ["milestone_status", "pending_owner_gate", "revision"];
  assert.deepEqual(keys(task(2, true)), [...stable, "turn_guidance/recommended_action"]);
  assert.deepEqual(keys(task(3, false)), stable);
  assert.deepEqual(keys(task(4, true, "unavailable")), ["pending_owner_gate"]);
  for (const surface of ["quota_packet", "complete_turn", "managed_model_input"]) {
    const managed = surface === "managed_model_input";
    const path = managed ? ["request", "task_context", ...contract] : contract;
    const wrap = (value: JsonObject) => managed ? {instructions: long, request: {task_context: value}} : value;
    let baseline = packetFull(wrap(task(2, true)), "initial", surface);
    for (const [id, revision, failed] of [["same", 2, true], ["fixed", 3, false], ["again", 4, true]] as const) {
      const context = wrap(task(revision, failed));
      const current = packetFull(context, id, surface);
      const delta = prepareContextDelivery({scope, surface, context, capture_id: id, baseline,
        continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
      assert.equal(delta.mode, "delta");
      assert.equal(inline(delta, [...path, "revision"]), revision);
      assert.equal(inline(delta, [...path, "milestone_status"]), failed ? "blocked_m1_prerequisite" : "ratchet_promoted");
      assert.equal(inline(delta, [...path, "turn_guidance", "recommended_action"]), failed ? advice : undefined);
      assert.ok(!JSON.stringify(delta).includes(long));
      assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current}).context, context);
      baseline = current;
    }
  }
});

test("current Goal and scoped outcome stay literal across file and model deltas", () => {
  const goal = "Deliver the accepted result.", selected = "Resume on the original turn.";
  const source = {source: "goal_acceptance", ordering: "before_work", content: {
    status: "loaded", decision_read_from_provider: true, legacy_fallback_used: false, provider_revision: "v1",
    outcome_context: {schema_version: "outcome_context_navigation_v1", goal_id: "goal", agent_id: "agent",
      todo_id: "task", provider_revision: "v1", outcome_revision: 3, coverage_complete: true, suggested_outcome_ids: ["mine"]},
    goal_acceptance_contract: {goal_objective: {objective: goal, revision: 2, digest: "current"},
      outcome_requirements: {schema_version: "loopx_goal_outcomes_v0", revision: 3, current_lifetime: true,
        outcomes: [{id: "other", objective: long}, {id: "mine", objective: selected, requirements: [long]}]}}}};
  const task = {goal_id: "goal", agent_identity: {agent_id: "agent"}, selected_todo: {todo_id: "task"},
    interaction_contract: {agent_channel: {work_context: {complete: true, sources: [source]}}}};
  for (const surface of ["quota_packet", "complete_turn", "managed_model_input"]) {
    const managed = surface === "managed_model_input";
    const prefix = managed ? ["request", "task_context"] : [];
    const path = [...prefix, "interaction_contract", "agent_channel", "work_context", "sources", 0,
      "content", "goal_acceptance_contract"];
    const context = managed ? {instructions: long, request: {task_context: task}} : task;
    const baseline = packetFull(context, "capture-a", surface);
    const current = packetFull(context, "capture-b", surface);
    const delta = prepareContextDelivery({scope, surface, context, capture_id: "capture-b", baseline,
      continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
    assert.equal(delta.mode, "delta");
    assert.equal(inline(delta, [...path, "goal_objective", "objective"]), goal);
    assert.equal(inline(delta, [...path, "outcome_requirements", "outcomes", 1, "objective"]), selected);
    assert.ok(!JSON.stringify(delta).includes(long));
    assert.equal(restoreContextDelivery({delivery: delta, baseline, current}).mode, "delta");
    const amended = structuredClone(task);
    const content = amended.interaction_contract.agent_channel.work_context.sources[0].content;
    content.goal_acceptance_contract.goal_objective.objective = "Stop before publication.";
    content.goal_acceptance_contract.goal_objective.revision++;
    content.outcome_context.agent_id = "another-agent";
    const changed = prepareContextDelivery({scope, surface, capture_id: "capture-c", baseline,
      context: managed ? {instructions: long, request: {task_context: amended}} : amended,
      continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
    assert.equal(inline(changed, [...path, "goal_objective", "objective"]), "Stop before publication.");
    assert.equal(inline(changed, [...path, "outcome_requirements", "outcomes", 1, "objective"]), undefined);
  }
});

test("a replan keeps its Goal across a restart without repeating the acceptance tree", () => {
  const core_goal = {objective: "Complete the handoff.", objective_missing: false, acceptance_contract: {history: long}};
  const task_context = {autonomous_replan_obligation: {replan_context: {core_goal}}};
  const context = {instructions: long, request: {task_context}};
  const surface = "managed_model_input", baseline = packetFull(context, "before", surface);
  const delta = prepareContextDelivery({scope, surface, context, capture_id: "after", baseline,
    continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
  const path = ["request", "task_context", "autonomous_replan_obligation", "replan_context", "core_goal"];
  assert.equal(inline(delta, [...path, "objective"]), core_goal.objective);
  assert.equal(inline(delta, [...path, "objective_missing"]), false);
  assert.equal(inline(delta, [...path, "acceptance_contract"]), undefined);
  const current = packetFull(context, "after", surface);
  const stripped = {...delta, changes: null};
  assert.equal(restoreContextDelivery({delivery: stripped, baseline, current}).mode, "full");
});

test("quota and Turn replay original Goal intent without replaying the complete acceptance tree", () => {
  for (const surface of ["quota_packet", "turn_envelope"]) {
    const horizon = {schema_version: "quota_planning_horizon_v0", goal_id: "goal", agent_id: "agent",
      core_goal: {objective: "Deliver the original Goal; stop before publication.", objective_source: "active_state",
        objective_missing: false, read_action: "read-current-goal", acceptance_contract: {requirements: [long]}},
      work_items: [{todo_id: "a", text: long}, {todo_id: "b", text: long}], relations: [],
      unknown_future_constraint: {stop: true}};
    const before: JsonObject = surface === "quota_packet" ? {planning_horizon: horizon}
      : {action: {delivery_allowed: true, planning_horizon: horizon}};
    const path = surface === "quota_packet" ? ["planning_horizon"] : ["action", "planning_horizon"];
    const baseline = packetFull(before, "capture-a", surface);
    const delta = packetWarm(before, baseline, surface);
    const file = prepareContextDelivery({scope, surface, context: before, capture_id: "file", baseline,
      continuity: {basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
    assert.equal(inline(file, [...path, "core_goal", "objective"]), horizon.core_goal.objective);
    assert.ok(!JSON.stringify(file).includes(long));
    assert.equal(delta.mode, "delta");
    for (const [key, value] of Object.entries(horizon.core_goal)) if (key !== "acceptance_contract")
      assert.deepEqual(inline(delta, [...path, "core_goal", key]), value);
    assert.equal(inline(delta, [...path, "core_goal", "acceptance_contract"]), undefined);
    assert.equal(inline(delta, [...path, "work_items"]), undefined);
    assert.deepEqual(inline(delta, [...path, "unknown_future_constraint"]), {stop: true});
    const current = structuredClone(before);
    const next = (surface === "quota_packet" ? current.planning_horizon
      : (current.action as JsonObject).planning_horizon) as typeof horizon;
    next.core_goal.objective = "Keep the corrected original Goal and its new stop.";
    next.core_goal.acceptance_contract.requirements.push("A late cumulative requirement.");
    next.work_items.reverse();
    const changed = packetWarm(current, baseline, surface), capture = packetFull(current, "capture-b", surface);
    assert.deepEqual(inline(changed, [...path, "core_goal", "objective"]), next.core_goal.objective);
    assert.deepEqual(restoreContextDelivery({delivery: changed, baseline, current: capture}).context, current);
    assert.deepEqual(restoreContextDelivery({delivery: changed, current: capture}).context, current);
  }
});

test("Turn capsule reuses complete guidance but repeats current closure and unknown controls", () => {
  const value = {action: {delivery_allowed: true}, contract_capsule: {vision_continuation_audit: {
    required: true, required_before_closeout: [long], authoritative_evidence_kinds: ["source"],
    not_satisfied_by: ["a receipt"], unknown_future_gate: {allowed: false},
    vision_gap_judge: {done: false, decision: "continue", external_research_instruction: long,
      research_writeback_required_when_used: ["source", "finding"]}}}};
  const baseline = packetFull(value, "capture-a", "turn_envelope");
  const delta = packetWarm(value, baseline, "turn_envelope");
  assert.equal(delta.mode, "delta");
  const prefix = ["contract_capsule", "vision_continuation_audit"];
  assert.equal(inline(delta, [...prefix, "required"]), true);
  assert.equal(inline(delta, [...prefix, "vision_gap_judge", "done"]), false);
  assert.deepEqual(inline(delta, [...prefix, "unknown_future_gate"]), {allowed: false});
  assert.equal(inline(delta, [...prefix, "vision_gap_judge", "external_research_instruction"]), undefined);
  const current = structuredClone(value);
  current.contract_capsule.vision_continuation_audit.vision_gap_judge.decision = "stop";
  const changed = packetWarm(current, baseline, "turn_envelope");
  assert.equal(inline(changed, [...prefix, "vision_gap_judge", "decision"]), "stop");
  assert.deepEqual(restoreContextDelivery({delivery: changed, baseline,
    current: packetFull(current, "capture-b", "turn_envelope")}).context, current);
});

test("registered branch evidence can be reused without retaining selection or resume authority", () => {
  for (const surface of ["work_context", "quota_packet", "turn_envelope"]) {
    const work = evidenceContext(), harness = source(work, 0).harness as JsonObject;
    harness.selected_branches = [{todo_id: "a", selection_status: "selected", status: "open", resume_ready: true,
      typed_evidence_audit: {nodes: [{node_id: "node-a", title: long}], findings: [{status: "confirmed", finding: long}]}}];
    harness.link_evidence_template = ["loopx", "todo", "update", "--todo-id", "<todo-id>", "--evidence", long];
    const before: JsonObject = surface === "work_context" ? work
      : surface === "quota_packet" ? {interaction_contract: {agent_channel: {work_context: work}}} : {work_context: work};
    const root = surface === "work_context" ? [] : surface === "quota_packet"
      ? ["interaction_contract", "agent_channel", "work_context"] : ["work_context"];
    const path = [...root, "sources", 0, "content", "harness"];
    const baseline = packetFull(before, "capture-a", surface), delta = packetWarm(before, baseline, surface);
    assert.equal(delta.mode, "delta");
    assert.equal(inline(delta, [...path, "selected_branches", 0, "todo_id"]), "a");
    assert.equal(inline(delta, [...path, "selected_branches", 0, "resume_ready"]), true);
    assert.equal(inline(delta, [...path, "selected_branches", 0, "typed_evidence_audit"]), undefined);
    const current = structuredClone(before);
    let next: unknown = current;
    for (const key of [...path, "selected_branches", 0]) next = (next as Record<string | number, unknown>)[key];
    const branch = next as JsonObject;
    branch.selection_status = "rejected"; branch.resume_ready = false;
    branch.typed_evidence_audit = {findings: [{status: "refuted", finding: "New counterexample."}]};
    const changed = packetWarm(current, baseline, surface), capture = packetFull(current, "capture-b", surface);
    assert.equal(inline(changed, [...path, "selected_branches", 0, "resume_ready"]), false);
    assert.deepEqual(restoreContextDelivery({delivery: changed, baseline, current: capture}).context, current);
    const unchangedCapture = packetFull(before, "capture-b", surface);
    // Reconstructing the same data is insufficient if unchanged live controls
    // were omitted from this input rather than supplied in the current frame.
    assert.equal(restoreContextDelivery({delivery: {...delta, changes: null}, baseline,
      current: unchangedCapture}).mode, "full");
  }
});

test("whole packet reuses complete projections; live controls and unknown fields remain inline", () => {
  const before = packet(), baseline = packetFull(before), current = structuredClone(before);
  const cli = ((current.interaction_contract as JsonObject).cli_channel as JsonObject);
  const plan = cli.settlement_plan as JsonObject;
  plan.identity = {turn: "turn-b"};
  (plan.ordered_steps as JsonObject[])[1].command_template = "writeback-b";
  const delta = packetWarm(current, baseline);
  assert.equal(delta.mode, "delta");
  for (const [path, value] of [
    [["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps", 1, "optional_attachments", 0, "required"], false],
    [["handoff_readiness", "ready"], false], [["automation_liveness", "pause_allowed"], false],
    [["autonomous_replan_scope", "owner_agent_ids"], ["agent"]], [["should_run"], true], [["unknown_future_control", "allowed"], false],
    [["selected_todo", "claimed_by"], "agent"], [["goal_boundary", "approval"], "pending"],
    [["interaction_contract", "agent_channel", "delivery_allowed"], true],
    [["interaction_contract", "cli_channel", "settlement_plan", "identity", "turn"], "turn-b"],
    [["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps", 0, "command_condition"], "todo_complete"],
    [["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps", 1, "command_template"], "writeback-b"],
  ] as [(string | number)[], unknown][]) assert.deepEqual(inline(delta, path), value, JSON.stringify(path));
  const recovered = restoreContextDelivery({delivery: delta, baseline, current: packetFull(current, "capture-b")});
  assert.equal(recovered.mode, "delta"); assert.deepEqual(recovered.context, current);
  assert.equal(inline(delta, ["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps",
    1, "optional_attachments", 0, "optional_execution_observation_example"]), undefined);
  assert.ok(JSON.stringify(delta).length < JSON.stringify(current).length / 3);
  assert.equal(inline(delta, ["planning_horizon"]), undefined);
  // A forged wire can reconstruct correctly yet omit an unchanged live gate.
  const broken = structuredClone(delta);
  const changes = broken.changes as JsonObject;
  delete ((changes.values as JsonObject)?.should_run !== undefined
    ? changes.values as JsonObject : changes.changed as JsonObject).should_run;
  assert.equal(restoreContextDelivery({delivery: broken, baseline, current: packetFull(current, "capture-b")}).mode, "full");
});

test("native delta controls are usable without an executable copy of the baseline", () => {
  const current = packet(), baseline = packetFull(current);
  const cli = (current.interaction_contract as JsonObject).cli_channel as JsonObject;
  cli.selection_command = {command_args_template: "select-current-task"};
  const delta = prepareContextDelivery({context: current, scope, capture_id: "capture-b", surface: "quota_packet",
    baseline, continuity: {basis: "native_hook_assumption", capture_bytes_verified: true, target: baseline.target}});
  // This reader has only the serialized new input, as after a tool-process
  // restart. Retained requirement text belongs to model context, not this reader.
  const input = JSON.parse(JSON.stringify(delta)) as JsonObject;
  assert.equal(input.mode, "delta");
  assert.equal(inline(input, ["interaction_contract", "cli_channel", "selection_command", "command_args_template"]),
    "select-current-task");
  assert.equal(inline(input, ["interaction_contract", "cli_channel", "settlement_plan", "ordered_steps", 1, "command_template"]),
    "writeback-a");
  assert.equal(inline(input, ["goal_boundary", "approval"]), "pending");
  // Actual baseline loss still requires the immutable current full capture.
  const recovered = restoreContextDelivery({delivery: input, current: packetFull(current, "capture-b")});
  assert.equal(recovered.mode, "full");
  assert.deepEqual(recovered.context, current);
});

test("array edits preserve append, removal, reorder, duplicate entries and exact scalar types", () => {
  const before = packet(), baseline = packetFull(before);
  const old = (before.planning_horizon as JsonObject).work_items as JsonObject[];
  const cases: unknown[] = [[], [old[1]], [...old, {id: "three", body: long}], [old[1], old[0]],
    [old[0], old[0]], [null, "", false, 0],
    ["\"\\\n\t\u0000", "完整🙂", "\ud800", "\udfff", 1e-7, 1e21],
    [{"\"\\\n\u0000": [null, false, "完整🙂"], "\ud800": {values: [], items: {}}}],
    null, "", {items: old},
    [{...old[0], late_constraint: "STOP now", revision: "r2"}, old[1]]];
  for (const items of cases) {
    const current = {...before, planning_horizon: {work_items: items}};
    const delta = packetWarm(current, baseline);
    const capture = packetFull(current, "capture-b");
    const restored = delta.mode === "full" ? delta : restoreContextDelivery({delivery: delta, baseline, current: capture});
    assert.deepEqual(restored.context, current);
  }
  assert.deepEqual(before, packet());
});

test("JSON property names are data; prototype keys never become assignment paths", () => {
  const before = packet(), baseline = packetFull(before), current = structuredClone(before);
  current.planning_horizon = JSON.parse('{"__proto__":{"unsafe":true},"constructor":null,"removed":false}');
  const delta = packetWarm(current, baseline);
  const restored = restoreContextDelivery({delivery: delta, baseline, current: packetFull(current, "capture-b")});
  assert.deepEqual(restored.context, current);
  assert.equal(({} as JsonObject).unsafe, undefined);
});

test("quota and Turn use one codec but cannot borrow another surface's baseline", () => {
  const value = packet(), quota = packetFull(value), turn = {schema_version: "loopx_turn_envelope_v0",
    action: {kind: "run", allowed: true}, work_context: context(), writeback: {settlement_plan:
      ((value.interaction_contract as JsonObject).cli_channel as JsonObject).settlement_plan}};
  const baseline = packetFull(turn, "capture-a", "turn_envelope");
  assert.equal(packetWarm(turn, quota, "turn_envelope").mode, "full");
  const delta = packetWarm(turn, baseline, "turn_envelope");
  assert.equal(delta.mode, "delta");
  assert.equal(inline(delta, ["action", "allowed"]), true);
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline,
    current: packetFull(turn, "capture-b", "turn_envelope")}).context, turn);
});


test("legacy quota fields are bound by the existing adapter, never caller data", () => {
  const value: JsonObject = {...packet(), heartbeat_recommendation: {reason: long}};
  const baseline = evaluateTurnEnvelope({operation: "context_delivery", context: value,
    scope, capture_id: "capture-a", surface: "quota_packet"});
  const request = {context: value, scope, capture_id: "capture-b", surface: "quota_packet", baseline,
    retained: {complete: true, target: baseline.target}, legacyQuotaFields: ["unknown_future_control"]};
  const delta = evaluateTurnEnvelope({...request, operation: "context_delivery"});
  assert.equal(delta.mode, "delta");
  assert.equal(inline(delta, ["heartbeat_recommendation"]), undefined);
  assert.deepEqual(inline(delta, ["unknown_future_control"]), value.unknown_future_control);
  const current = evaluateTurnEnvelope({operation: "context_delivery", context: value,
    scope, capture_id: "capture-b", surface: "quota_packet"});
  const restored = evaluateTurnEnvelope({operation: "context_recovery", current, delivery: delta, baseline});
  assert.equal(restored.mode, "delta");
  assert.deepEqual(restored.context, value);
  // A direct codec call has no legacy binding and conservatively refreshes it.
  assert.deepEqual(inline(prepareContextDelivery(request), ["heartbeat_recommendation"]), value.heartbeat_recommendation);
});

test("file comparisons cannot inherit another lifetime of the same Goal", () => {
  const original = {goal_id: scope.goal_id, goal_instance_id: "ginst_" + "a".repeat(32)};
  const replacement = {...original, goal_instance_id: "ginst_" + "b".repeat(32)};
  for (const surface of ["quota_packet", "complete_turn", "managed_model_input"]) {
    const capture = (ref: unknown, id: string) => {
      const fields = ref === undefined ? {} : {goal_ref: ref};
      const context = surface === "managed_model_input"
        ? {instructions: long, request: {...fields, task_context: {goal_id: scope.goal_id}}}
        : {...fields, goal_id: scope.goal_id, body: long};
      return {surface, scope, context, capture_id: id};
    };
    if (surface === "managed_model_input") {
      const baseline = prepareContextDelivery(capture(original, "first"));
      const context = {instructions: long, request: {goal_ref: original, task_context: {goal_ref: replacement}}};
      const conflict = prepareContextDelivery({context, surface, scope, baseline, capture_id: "second",
        continuity: {basis: "captured_file", target: baseline.target, capture_bytes_verified: true}});
      assert.equal(conflict.mode, "full");
    }
    for (const [before, after, mode] of [
      [original, original, "delta"], [original, replacement, "full"],
      [original, undefined, "full"], [undefined, replacement, "full"],
      [{goal_id: "goal"}, {goal_id: "goal"}, "full"],
      [{...original, goal_id: "other"}, {...original, goal_id: "other"}, "full"],
    ]) {
      const baseline = prepareContextDelivery(capture(before, "prior"));
      const next = capture(after, "current");
      const delivery = prepareContextDelivery({...next, baseline, continuity: {
        basis: "captured_file", target: baseline.target, capture_bytes_verified: true}});
      assert.equal(delivery.mode, mode, surface);
      const current = prepareContextDelivery(next);
      const restored = restoreContextDelivery({baseline, delivery, current});
      assert.equal(restored.mode, mode);
      assert.deepEqual(restored.context, next.context);
    }
  }
});

test("an identical foreign source cannot seed or reuse a scoped file delta", () => {
  const owner = {goal_id: scope.goal_id, agent_id: scope.agent_id};
  const foreign = {...owner, agent_id: "elsewhere"};
  for (const [surface, context] of [
    ["quota_packet", {...owner, agent_identity: foreign, body: long}],
    ["complete_turn", {...owner, goal_id: "elsewhere", body: long}],
    ["managed_model_input", {instructions: long, request: {task_context: {agent_identity: foreign}}}],
    ["managed_model_input", {instructions: long, request: {task_context: {}, detail_ref: {captured_decision: foreign}}}],
  ] as const) {
    const request = {scope, surface, context};
    const baseline = prepareContextDelivery({...request, capture_id: "first"});
    const current = prepareContextDelivery({...request, capture_id: "second"});
    const delivery = prepareContextDelivery({...request, capture_id: "second", baseline,
      continuity: {basis: "captured_file", target: baseline.target, capture_bytes_verified: true}});
    assert.equal(delivery.mode, "full", surface);
    const old = {schema_version: baseline.schema_version, mode: "delta", continuity_basis: "captured_file",
      base: baseline.target, target: current.target, ancestry: 1, changes: null};
    const restored = restoreContextDelivery({baseline, delivery: old, current});
    assert.equal(restored.reason, "automatic_full_recovery");
    assert.deepEqual(restored.context, context);
  }
});

test("recovery of an old cross-instance delta returns only the current full file", () => {
  const capture = (id: string) => prepareContextDelivery({scope, surface: "quota_packet", capture_id: id,
    context: {goal_ref: {goal_id: scope.goal_id, goal_instance_id: "ginst_" + id.repeat(32)}, body: long}});
  const baseline = capture("a"), current = capture("b");
  // A valid, reconstructible pre-fix wire with both original digests.
  const delivery = {schema_version: baseline.schema_version, mode: "delta", continuity_basis: "captured_file",
    base: baseline.target, target: current.target, ancestry: 1,
    changes: {changed: {goal_ref: {changed: {goal_instance_id: {value: "ginst_" + "b".repeat(32)}}}}}};
  const restored = restoreContextDelivery({baseline, delivery, current});
  assert.equal(restored.reason, "automatic_full_recovery");
  assert.deepEqual(restored.context, current.context);
});

test("verified file deltas inherit unchanged controls within an epoch without retained-input claims", () => {
  const original = {ok: true, goal_id: "goal", controls: {stop: false, owner: "agent"},
    context_details: {unread_context_index: {pointers: ["/support"]}},
    opaque_control: "Unknown controls also remain available in the exact file. ".repeat(400)};
  const baseline = full(original);
  const nextScope = {...scope};
  const current = {...original, controls: {...original.controls, stop: true}};
  const args = {context: current, scope: nextScope, capture_id: "capture-2"};
  const continuity = {basis: "captured_file", target: baseline.target, capture_bytes_verified: true};
  const delta = prepareContextDelivery({...args, baseline, continuity});
  assert.equal(delta.mode, "delta");
  assert.equal(delta.continuity_basis, "captured_file");
  assert.ok(JSON.stringify(delta).length < JSON.stringify(current).length / 3);
  const restored = restoreContextDelivery({delivery: delta, baseline, current: prepareContextDelivery(args)});
  assert.equal(restored.mode, "delta");
  assert.deepEqual(restored.context, current);
  for (const key of ["goal_id", "agent_id", "session_id", "context_epoch", "continuity_generation"]) {
    assert.equal(prepareContextDelivery({...args, scope: {...nextScope, [key]: "other"}, baseline, continuity}).mode, "full");
  }
  for (const invalid of [undefined, {...continuity, capture_bytes_verified: false}, {...continuity, target: {}}]) {
    assert.equal(prepareContextDelivery({...args, baseline, continuity: invalid}).mode, "full");
  }
  const corrupted = {...delta, changes: {value: original}};
  const fallback = restoreContextDelivery({delivery: corrupted, baseline, current: prepareContextDelivery(args)});
  assert.equal(fallback.reason, "automatic_full_recovery");
  assert.deepEqual(fallback.context, current);
});

test("file deltas retain their current supporting route and restore historical whole-index encodings", () => {
  const indexPath = ["context_details", "unread_context_index"];
  const pointers = Array.from({length: 250}, (_, i) => `/acceptance/outcomes/${i}/requirements/0/agent_review/note`);
  // Retain enough unchanged work for both contemporary and historical deltas.
  const context = {objective: "Keep this complete Goal, constraints and stop conditions. ".repeat(200),
    context_details: {instruction: "Read supporting evidence before dependent work.",
    unread_context_index: {source: {path: "/first.json", sha256: "a".repeat(64)},
      coverage_confirmed: false, read_before_dependent_work: true, pointers, source_blocks: []}}};
  const baseline = full(context);
  const current = structuredClone(context);
  const index = current.context_details.unread_context_index;
  index.source = {path: "/current.json", sha256: "b".repeat(64)};
  index.pointers[2] = "/acceptance/outcomes/2/sources";
  const args = {scope, capture_id: "capture-2", context: current};
  const continuity = {basis: "captured_file", target: baseline.target, capture_bytes_verified: true};
  const request = {...args, baseline, continuity};
  const expected = prepareContextDelivery(args);
  const compact = encodeContextDelivery(request, [], new WeakMap(), fileNavigationPaths(current));
  assert.equal(compact.mode, "delta");
  assert.deepEqual(inline(compact, [...indexPath, "source"]), index.source);
  assert.deepEqual(inline(compact, [...indexPath, "read_before_dependent_work"]), true);
  assert.equal(inline(compact, [...indexPath, "pointers", 100]), undefined);
  assert.match(String(compact.instruction), /unread_context_index to recovery\.command/);
  const reconstructed = restoreContextDelivery({delivery: compact, baseline, current: expected});
  assert.equal(reconstructed.mode, "delta");
  assert.deepEqual(reconstructed.context, current);
  const historical = encodeContextDelivery(request, [], new WeakMap(), [indexPath]);
  assert.equal(historical.mode, "delta");
  assert.deepEqual(inline(historical, indexPath), index);
  const restored = restoreContextDelivery({delivery: historical, baseline, current: expected});
  assert.equal(restored.mode, "delta");
  assert.deepEqual(restored.context, current);
  assert.ok(JSON.stringify(compact).length < JSON.stringify(historical).length / 2);
  const unknown = {context_details: {...current.context_details,
    unread_context_index: {...index, future_obligation: true}}};
  assert.deepEqual(fileNavigationPaths(unknown), [indexPath]);
});

test("file epochs survive ordinary resume but rotate once for an actual compaction", () => {
  const state = {session_id: "native", cwd: "/workspace", context_epoch: "original",
    recovery: {continuity_basis: "captured_file", target: {context_epoch: "original"}}, pending: {}};
  const event = {hook_event_name: "SessionStart", source: "resume", session_id: "native", cwd: "/workspace"};
  const resumed = updateNativeContextLifecycle({state, event, new_epoch: "unused", pages: []});
  assert.equal(resumed.context_epoch, "original");
  assert.equal(resumed.pending, undefined);
  assert.equal(resumed.candidate, undefined);
  const compacted = updateNativeContextLifecycle({state: resumed,
    event: {...event, hook_event_name: "PostCompact"}, new_epoch: "next", pages: []});
  assert.equal(compacted.context_epoch, "next");
  const repeated = updateNativeContextLifecycle({state: compacted,
    event: {...event, source: "compact"}, new_epoch: "do-not-rotate-again", pages: []});
  assert.deepEqual(repeated, compacted);
});

test("file delta recovery preserves inherited numeric leaves across sibling edits", () => {
  const original = {body: long, state: {number: 1, a: false, b: false, c: false}, array: [0, "old"]};
  const current = {...original, state: {...original.state, a: true, b: true, c: true}, array: [0, "new"]};
  const baseline = full(original), complete = full(current, "capture-2");
  const delta = prepareContextDelivery({context: current, scope, capture_id: "capture-2", baseline,
    continuity: {basis: "captured_file", target: baseline.target, capture_bytes_verified: true}});
  assert.equal(delta.mode, "delta");
  const changes = delta.changes as {changed: Record<string, JsonObject>};
  assert.deepEqual(changes.changed.state, {values: {a: true, b: true, c: true}});
  assert.deepEqual(changes.changed.array, {items: {"1": {value: "new"}}});
  const restored = restoreContextDelivery({delivery: delta, baseline, current: complete});
  assert.equal(restored.mode, "delta");
  assert.deepEqual(restored.context, current);
});

test("selected-scope replay survives candidate invalidation and rotates into the new epoch", () => {
  const scope = {session_id: "native", context_epoch: "epoch-1"};
  const state = {
    session_id: "native",
    cwd: "/workspace",
    context_epoch: "epoch-1",
    read_scope: scope,
    candidate: {basis: NATIVE_CONTEXT_BASIS, capture_bytes_verified: true, native_resume: {reader_start: 100}},
    consumed_pointers: {"/a": "sha256:aaa", "/b": "sha256:bbb"},
    confirmed_read_sections: ["/a", "/b"],
    selected_resume: {scope, epoch: "epoch-1", selections: {}},
  };
  const event = {hook_event_name: "SessionStart", source: "resume", session_id: "native", cwd: "/workspace"};
  const rotated = updateNativeContextLifecycle({
    state, event, new_epoch: "epoch-2", resume_verified: false,
    resume_sections: {"/a": "sha256:aaa", "/b": "sha256:stale"},
  });
  assert.equal(rotated.context_epoch, "epoch-2");
  assert.equal(rotated.candidate, undefined);
  assert.deepEqual(rotated.read_scope, {session_id: "native", context_epoch: "epoch-2"});
  assert.deepEqual(rotated.consumed_pointers, {"/a": "sha256:aaa"});
  assert.deepEqual(rotated.confirmed_read_sections, ["/a"]);
  assert.deepEqual((rotated.selected_resume as JsonObject).epoch, "epoch-2");
  assert.deepEqual((rotated.selected_resume as JsonObject).scope, rotated.read_scope);

  const cleared = updateNativeContextLifecycle({
    state: rotated, event, new_epoch: "epoch-3", resume_verified: false, resume_sections: {},
  });
  assert.equal(cleared.context_epoch, "epoch-2");
  assert.equal(cleared.consumed_pointers, undefined);
  assert.equal(cleared.confirmed_read_sections, undefined);
  assert.equal(cleared.selected_resume, undefined);
});

test("a managed Inbox compares only verified files and preserves every page and fresh offer", () => {
  const surface = "managed_inbox";
  const evidence = "Read the complete request and assess the original result.".repeat(420);
  const prior = {pages: [{items: [{brief: {evidence}}]},
    {peer_returns: {items: [{text: evidence, read_token: "first"}]}}]};
  const current = {pages: [prior.pages[0], {peer_returns: {items: [{text: evidence, read_token: "current"}]}},
    {operation_handoffs: [{id: "later"}]}]};
  const baseline = prepareContextDelivery({context: prior, scope, surface, capture_id: "before"});
  const next = {context: current, scope, surface, capture_id: "after"};
  const continuity = {basis: "captured_file", capture_bytes_verified: true, target: baseline.target};
  const delta = prepareContextDelivery({...next, baseline, continuity});
  const full = prepareContextDelivery(next);
  assert.equal(delta.mode, "delta");
  assert.match(JSON.stringify(delta.changes), /current/);
  assert.doesNotMatch(JSON.stringify(delta.changes), /first/);
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current: full}).context, current);
  for (const change of [{changes: {}}, {continuity_basis: "native_hook_assumption"}]) {
    const restored = restoreContextDelivery({delivery: {...delta, ...change}, baseline, current: full});
    assert.equal(restored.mode, "full");
    assert.deepEqual(restored.context, current);
  }
  for (const change of [
    {retained: {target: baseline.target, complete: true}},
    {continuity: {...continuity, basis: "native_hook_assumption"}},
    {continuity: {...continuity, capture_bytes_verified: false}},
    {continuity, scope: {...scope, agent_id: "other"}},
    {continuity, surface: "managed_model_input"},
    {continuity, capture_id: "before"},
  ]) assert.equal(prepareContextDelivery({...next, baseline, ...change}).mode, "full");
});

test("the managed first read keeps the attached Quota obligations and an exact saved address", () => {
  const source = {path: "source.json", sha256: "a".repeat(64)};
  const index = {source, coverage_confirmed: false, read_before_dependent_work: true,
    pointers: ["/source/evidence"], source_blocks: ["/work/source"]};
  const prepare = (extras: JsonObject, enabled = true) => {
    const details = {...source, instruction: "Read before dependent work.", unread_context_index: {...index, ...extras}};
    const task = {context_details: details, goal_boundary: {stop: ["publish"]}};
    const request = {scope, context: {instructions: "Inspect", request: {task_context: task}},
      surface: "managed_model_input", capture_id: "first"};
    const original = structuredClone(request);
    const full = prepareContextDelivery(request);
    const {initial_read_plan: opening, ...wire} = prepareContextDelivery({...request, include_initial_read_plan: enabled});
    assert.deepEqual(request, original);
    assert.deepEqual(wire, full);
    return {opening, header: fileNavigationPaths(task)};
  };
  const {opening, header} = prepare({});
  assert.deepEqual(opening, {supporting_pointer_list: "/request/task_context/context_details/unread_context_index/pointers"});
  assert.deepEqual(header.map(path => path.at(-1)), ["source", "coverage_confirmed", "read_before_dependent_work"]);
  assert.equal(prepare({}, false).opening, undefined);
  for (const extra of [{obligation: "review"}, {read_before_dependent_work: false}, {pointers: [false]},
    {source_blocks: [3]}, {coverage_confirmed: true}]) {
    const unknown = prepare(extra);
    assert.equal(unknown.opening, undefined);
    assert.deepEqual(unknown.header, [["context_details", "unread_context_index"]]);
  }
  assert.equal(prepare({source: {...source, path: "other.json"}}).opening, undefined);
  assert.equal(prepare({source: {...source, sha256: "f".repeat(64)}}).opening, undefined);
});

test("oversized acceptance is a required read, including when relevance is unknown", () => {
  const outcomes = [{id: "required", objective: "核".repeat(24_000)}];
  const requirements = {schema_version: "loopx_goal_outcomes_v0", outcomes};
  const source = {source: "goal_acceptance", ordering: "before_work", content: {
    status: "loaded", outcome_context: {coverage_complete: false},
    goal_acceptance_contract: {outcome_requirements: requirements},
  }};
  function plan(source: JsonObject, enabled = true) {
    const task = {interaction_contract: {agent_channel: {work_context: {sources: [source]}}}};
    const context = {instructions: "Verify", request: {task_context: task}};
    const request = {scope, context, surface: "managed_model_input", capture_id: "work"};
    const prior = structuredClone(request);
    const {initial_read_plan, ...wire} = prepareContextDelivery({...request, include_initial_read_plan: enabled});
    assert.deepEqual(request, prior);
    assert.deepEqual(wire, prepareContextDelivery(request));
    return initial_read_plan;
  }
  const selector = "/request/task_context/interaction_contract/agent_channel/work_context/sources/0/"
    + "content/goal_acceptance_contract/outcome_requirements/outcomes";
  const fallback = plan(source) as {required_outcomes: JsonObject[]};
  const [read] = fallback.required_outcomes;
  assert.equal(read.index, 0);
  assert.equal(read.selector, selector);
  assert.ok(String(read.instruction).includes("--select " + selector + ")"));
  const moderateOutcomes = [{id: "required", objective: "核".repeat(5_000)}];
  const combinedRequirements = {schema_version: "loopx_goal_outcomes_v0",
    outcomes: moderateOutcomes, acceptance_gaps: ["未完成项".repeat(5_000)]};
  assert.deepEqual(plan({...source, content: {...source.content, goal_acceptance_contract: {
    outcome_requirements: combinedRequirements,
  }}}), fallback);
  assert.equal(plan({...source, content: {...source.content, goal_acceptance_contract: {
    outcome_requirements: {...combinedRequirements, outcomes: [{id: "small", objective: "核".repeat(500)}]},
  }}}), undefined);
  assert.equal(plan(source, false), undefined);
  for (const overrides of [{source: "selected_todo"}, {ordering: "optional"},
    {content: {...source.content, read_complete: false}}]) assert.equal(plan({...source, ...overrides}), undefined);
  for (const change of [{schema_version: "other"}, {read_instruction: "Existing required instruction"},
    {outcomes: []}, {outcomes: [{id: "inline"}]}]) {
    assert.equal(plan({...source, content: {...source.content, goal_acceptance_contract: {
      outcome_requirements: {...requirements, ...change},
    }}}), undefined);
  }
});

test("managed file delta restores exactly and keeps unchanged execution controls literal", () => {
  const surface = "managed_model_input";
  const first = {instructions: "Original instruction. ".repeat(500), request: {turn_key: "first",
    detail_ref: {context_read: "read-current", replan_action_packet: {review: "review-current", writeback: "write-current"}},
    task_context: {normal_delivery_allowed: true,
      execution_obligation: {kind: "normal_run", must_attempt_work: true},
      goal_boundary: {write_scope: ["stage/file"], requires_parent_approval: ["publish"], guards: ["no-secrets"]},
      interaction_contract: {agent_channel: {must_attempt: true}}}}};
  const current = {...first, request: {...first.request, turn_key: "next"}};
  const baseline = prepareContextDelivery({context: first, scope, surface, capture_id: "first"});
  const next = {context: current, scope, surface, capture_id: "next"};
  const full = prepareContextDelivery(next);
  const delta = prepareContextDelivery({...next, baseline, continuity: {
    basis: "captured_file", capture_bytes_verified: true, target: baseline.target}});
  assert.equal(delta.mode, "delta");
  assert.match(JSON.stringify(delta.changes), /stage\/file/);
  assert.match(JSON.stringify(delta.changes), /requires_parent_approval/);
  assert.match(JSON.stringify(delta.changes), /no-secrets/);
  assert.match(JSON.stringify(delta.changes), /must_attempt_work/);
  assert.match(JSON.stringify(delta.changes), /normal_delivery_allowed/);
  for (const value of Object.values(first.request.detail_ref.replan_action_packet)) {
    assert.ok(JSON.stringify(delta.changes).includes(value));
  }
  assert.doesNotMatch(JSON.stringify(delta.changes), /Original instruction/);
  assert.deepEqual(restoreContextDelivery({delivery: delta, baseline, current: full}).context, current);
  const forged = {...delta, changes: {}};
  assert.equal(restoreContextDelivery({delivery: forged, baseline, current: full}).mode, "full");
});

test("managed opening uses the attached outcome selection only on the current task and provider", () => {
  const rows = ["one", "two"].map(id => ({id, objective: "criterion ".repeat(7000)}));
  const nav = {schema_version: "outcome_context_navigation_v1", goal_id: "goal", agent_id: "agent",
    todo_id: "work", coverage_complete: true, suggested_outcome_ids: ["two"], provider_revision: "p", outcome_revision: 7};
  const unbound = {...nav, coverage_complete: false, limitations: ["selected_work_unbound"],
    suggested_outcome_ids: ["one", "two"]};
  function plan(navigation: unknown, overrides = {}, outcomes: JsonObject[] = rows) {
    const source = {source: "goal_acceptance", ordering: "before_work", content: {status: "loaded",
      decision_read_from_provider: true, legacy_fallback_used: false, provider_revision: "p",
      outcome_context: navigation, goal_acceptance_contract: {outcome_requirements: {
        schema_version: "loopx_goal_outcomes_v0", current_lifetime: true, revision: 7, outcomes}}}};
    const task = {goal_id: "goal", agent_identity: {agent_id: "agent"}, selected_todo: {todo_id: "work"},
      effective_action: "normal_run", normal_delivery_allowed: true, vision_continuation_audit: {required: true},
      interaction_contract: {schema_version: "loopx_interaction_contract_v0", agent_channel: {delivery_allowed: true, work_context: {sources: [source]}}}, ...overrides};
    const context = {instructions: "Verify", request: {task_context: task}};
    const result = prepareContextDelivery({scope, context, surface: "managed_model_input",
      capture_id: "current", include_initial_read_plan: true});
    const reads = (result.initial_read_plan as JsonObject).required_outcomes as JsonObject[];
    const read = reads[0];
    if (read.inline) {
      const attached = initialContextReadPointers(task, []);
      const path = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes/";
      outcomes.forEach((_, i) => assert.equal(String(read.instruction).includes("--select /request/task_context" + path + i),
        attached.includes(path + i), "both hosts must choose the same original row"));
    }
    return read;
  }
  const linked = plan(nav);
  const selector = "/request/task_context/interaction_contract/agent_channel/work_context/sources/0/"
    + "content/goal_acceptance_contract/outcome_requirements/outcomes";
  assert.deepEqual(linked.inline, []);
  const small = {id: "two", requirements: [{description: "Verify"}]};
  assert.deepEqual(plan(nav, {}, [rows[0], small]).inline, [1]);
  assert.deepEqual(plan({...nav, suggested_outcome_ids: ["two", "one"]}, {}, [rows[0], small]).inline, []);
  assert.deepEqual(plan(nav, {}, [rows[0], {id: "two", summary_only: true}]).inline, []);
  assert.ok(String(linked.instruction).includes(selector + "/1"));
  assert.ok(!String(linked.instruction).includes(selector + "/0"));
  assert.ok(String(plan(unbound).instruction).includes('["one","two"]'));
  for (const fallback of [
    plan(null), plan({...nav, provider_revision: "old"}), plan({...nav, outcome_revision: 6}),
    plan({...nav, todo_id: "other"}), plan({...nav, agent_id: "other"}), plan({...nav, goal_id: "other"}),
    plan({...nav, suggested_outcome_ids: ["missing"]}), plan({...unbound, suggested_outcome_ids: ["one"]}),
    plan({...unbound, limitations: ["goal_wide_acceptance"]}), plan(nav, {}, [rows[1], rows[1]]),
    plan(nav, {replan_action_packet: {}}), plan(nav, {selected_todo_is_goal_completion: true}),
    plan(nav, {normal_delivery_allowed: false}),
    plan(nav, {}, [{id: "bad id"}, rows[1], rows[0]]),
  ]) {
    assert.equal(fallback.selector, selector);
    assert.ok(String(fallback.instruction).includes("read all outcomes"));
  }
});

test("managed openings batch only the remaining large required sections, keeping the captured baseline intact", () => {
  const content = {status: "loaded", text: "核".repeat(40_000)};
  const source = {source: "goal_state", ordering: "before_work", content};
  const task = {interaction_contract: {agent_channel: {work_context: {sources: [source]}}}};
  const plan = (value: JsonObject) => {
    const request = {scope, context: {instructions: "Read", request: {task_context: value}},
      surface: "managed_model_input", capture_id: "current"};
    const original = structuredClone(request);
    const {initial_read_plan, ...wire} = prepareContextDelivery({...request, include_initial_read_plan: true});
    assert.deepEqual(request, original);
    assert.deepEqual(wire, prepareContextDelivery(request));
    return initial_read_plan;
  };
  const path = ["interaction_contract", "agent_channel", "work_context", "sources", 0, "content"];
  assert.deepEqual(plan(task), {required_sections: [{path, selector: "/request/task_context/" + path.join("/")}]});
  assert.equal(plan({...task, read_before_work_command: "original"}), undefined);
  for (const row of [{...source, ordering: "optional"}, {...source, source: "unknown"},
    {...source, offloaded_fields: []}, {...source, content: {...content, ok: false}},
    {...source, content: {...content, status: "unknown"}}, {...source, content: {...content, read_complete: false}},
    {...source, content: {text: "small"}}]) {
    assert.equal(plan({interaction_contract: {agent_channel: {work_context: {sources: [row]}}}}), undefined);
  }
  const outcomes = {schema_version: "loopx_goal_outcomes_v0", outcomes: [{id: "a", objective: content.text}]};
  const acceptance = {source: "goal_acceptance", ordering: "before_work",
    content: {status: "loaded", goal_acceptance_contract: {outcome_requirements: outcomes}}};
  const combined = plan({interaction_contract: {agent_channel: {work_context: {sources: [source, acceptance]}}}}) as JsonObject;
  assert.deepEqual(combined.required_sections, (plan(task) as JsonObject).required_sections);
  assert.equal((combined.required_outcomes as JsonObject[])[0].index, 1);
});
