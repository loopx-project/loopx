/** Native lifecycle assumptions for optional context transport. No work authority.
 * Complete reader pages establish an explicit engineering assumption, not an
 * observation that the host retained those bytes in a later model request. */
import type {JsonObject} from "../effect_program.ts";
import {jsonObject, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";

export const NATIVE_CONTEXT_BASIS = "native_hook_assumption";
const COMPACTION_FOLD_HANDOFF_SCHEMA = "native_compaction_fold_handoff_v0";
const MAX_COMPACTION_HANDOFF_FOLDS = 4;
const MAX_COMPACTION_HANDOFF_ENTRY_CHARS = 2048;
const MAX_COMPACTION_HANDOFF_TOTAL_CHARS = 4096;

function foldDeliveryToken(replayKey: string, fold: JsonObject): string {
  const receiptId = typeof fold.completion_receipt_id === "string" ? fold.completion_receipt_id : "";
  const turnId = typeof fold.turn_instance_id === "string" ? fold.turn_instance_id : "";
  return JSON.stringify([replayKey, receiptId, turnId]);
}

function collectDeliveredFoldTokens(handoff: JsonObject): Set<string> {
  const tokens = new Set<string>();
  for (const field of ["prior_delivered_tokens", "covered_tokens"] as const) {
    const raw = handoff[field];
    if (!Array.isArray(raw)) continue;
    for (const item of raw) {
      if (typeof item === "string" && item) tokens.add(item);
    }
  }
  if (Array.isArray(handoff.folds)) {
    for (const rawEntry of handoff.folds) {
      const entry = jsonObject(rawEntry);
      if (entry && typeof entry.replay_key === "string" && entry.replay_key) {
        tokens.add(foldDeliveryToken(entry.replay_key, entry));
      }
    }
  }
  return tokens;
}

function pendingDelivery(value: unknown, epoch: unknown): JsonObject | null {
  const page = jsonObject(value);
  if (typeof epoch !== "string" || !epoch || page?.schema_version !== COMPACTION_FOLD_HANDOFF_SCHEMA
      || page.target_epoch !== epoch || page.delivered !== false) return null;
  return Array.isArray(page.folds) && page.folds.length ? page : null;
}

// Only reconcile an already staged delivery. Suppression history belongs
// to its source epoch and must not turn a pending neighbour into an ack.
function recoverDelivery(page: JsonObject, live: unknown, target: string): JsonObject | null {
  const prior = collectDeliveredFoldTokens({prior_delivered_tokens: page.prior_delivered_tokens});
  const accounted = collectDeliveredFoldTokens(page);
  const retained = new Map<string, [string, JsonObject]>();
  const rows = Array.isArray(page.folds) ? page.folds : [];
  for (const row of rows) {
    const entry = jsonObject(row);
    if (!entry || typeof entry.replay_key !== "string" || !entry.replay_key) continue;
    const token = foldDeliveryToken(entry.replay_key, entry);
    if (!prior.has(token)) retained.set(token, [entry.replay_key, {...entry, operator: "FoldToReceipt"}]);
  }
  const fresh = Object.entries(jsonObject(live) ?? {}).filter(([key, value]) => {
    const fold = jsonObject(value);
    return fold?.operator === "FoldToReceipt" && !accounted.has(foldDeliveryToken(key, fold));
  });
  if (!fresh.length && retained.size === rows.length) return {...page, target_epoch: target};
  // Re-render from remaining rows so removed text cannot leak through the
  // old combined body. Distinct revisions may share the same replay key.
  return buildCompactionFoldHandoff(Object.fromEntries(fresh), page.source_epoch, target, [], retained.values());
}

// A pending row can be rendered again at a smaller budget. A clipped list
// would look like the complete set of obligations on that second rendering.
function handoffFacts(fold: JsonObject, field: string): string[] | number {
  const count = fold["omitted_" + field];
  if (typeof count === "number" && Number.isSafeInteger(count) && count > 0) return count;
  const facts = fold["preserved_" + field];
  if (!Array.isArray(facts)) return [];
  // Pool the previous 16 × 256 character allowance, without splitting facts.
  return facts.every(item => typeof item === "string" && item.length > 0) &&
    facts.reduce((n, item) => n + item.length, 0) <= MAX_COMPACTION_HANDOFF_TOTAL_CHARS
    ? facts : facts.length;
}

function retainedFacts(fold: JsonObject, field: string): JsonObject {
  const facts = handoffFacts(fold, field);
  return typeof facts === "number"
    ? {["preserved_" + field]: [], ["omitted_" + field]: facts}
    : {["preserved_" + field]: facts};
}

// Preserve whole facts. Never present a sliced obligation as the full requirement.
function boundedReceipt(text: string, limit: number, fold: JsonObject): string {
  if (text.length <= limit) return text;
  let suffix = "...[truncated]";
  for (const field of ["open_obligations", "failure_facts"]) {
    const facts = handoffFacts(fold, field);
    const count = typeof facts === "number" ? facts : facts.length;
    if (!count) continue;
    const line = typeof facts === "number" ? "" : `\n${field}: ${JSON.stringify(facts)}`;
    // Reserve room for a receipt prefix and an explicit notice for the other field.
    suffix += line && suffix.length + line.length <= limit - 160
      ? line : `\n${field}: [${count} omitted; consult canonical state]`;
  }
  const prefix = text.slice(0, limit - suffix.length).replace(/[\uD800-\uDBFF]$/, "");
  return prefix.trimEnd() + suffix;
}

function buildCompactionFoldHandoff(
  rawFolds: unknown,
  sourceEpoch: unknown,
  targetEpoch: string,
  priorDeliveredTokens: readonly string[] = [],
  carried: Iterable<[string, JsonObject]> = [],
): JsonObject | null {
  const foldsObj = jsonObject(rawFolds);
  if (!foldsObj) return null;
  const verified: {replayKey: string; fold: JsonObject; rawText: string}[] = [];
  const coveredTokens: string[] = [];
  for (const [replayKey, rawValue] of [...carried, ...Object.entries(foldsObj)]) {
    const fold = jsonObject(rawValue);
    if (!fold || fold.operator !== "FoldToReceipt") continue;
    const rawText = typeof fold.replacement_text === "string" ? fold.replacement_text.trim() : "";
    if (!rawText) continue;
    coveredTokens.push(foldDeliveryToken(replayKey, fold));
    verified.push({replayKey, fold, rawText});
  }
  if (!verified.length) return null;
  const selected = verified.slice(-MAX_COMPACTION_HANDOFF_FOLDS);
  const retained = selected.map(({replayKey, fold, rawText}) => ({
    replay_key: replayKey,
    todo_id: typeof fold.todo_id === "string" ? fold.todo_id : null,
    turn_instance_id: typeof fold.turn_instance_id === "string" ? fold.turn_instance_id : null,
    completion_receipt_id: typeof fold.completion_receipt_id === "string" ? fold.completion_receipt_id : null,
    replacement_text: boundedReceipt(rawText, MAX_COMPACTION_HANDOFF_ENTRY_CHARS, fold),
    ...retainedFacts(fold, "failure_facts"),
    ...retainedFacts(fold, "open_obligations"),
  }));
  const srcEpochStr = typeof sourceEpoch === "string" && sourceEpoch ? sourceEpoch : null;
  const header = srcEpochStr && srcEpochStr !== targetEpoch
    ? `LoopX verified Todo semantic-unit fold handoff across compaction (${srcEpochStr} -> ${targetEpoch}):`
    : `LoopX verified Todo semantic-unit fold handoff across compaction (${targetEpoch}):`;
  // covered_tokens suppresses replay (including evictions). Only folds are presented.
  const omitted = verified.length - retained.length;
  const heading = header.length <= 512 ? header : "LoopX verified Todo fold handoff across compaction:";
  const title = omitted ? `${heading} [${omitted} earlier receipts omitted]` : heading;
  const budget = MAX_COMPACTION_HANDOFF_TOTAL_CHARS - title.length - 2 * retained.length;
  const fits = retained.reduce((n, row) => n + row.replacement_text.length, 0) <= budget;
  const share = Math.floor(budget / retained.length);
  const parts = retained.map(({replacement_text}, i) => {
    if (fits || replacement_text.length <= share) return replacement_text;
    const {rawText, fold} = selected[i];
    return boundedReceipt(rawText, share, fold);
  });
  const combined = [title, ...parts].join("\n\n");
  return {
    schema_version: COMPACTION_FOLD_HANDOFF_SCHEMA,
    source_epoch: srcEpochStr,
    target_epoch: targetEpoch,
    fold_count: retained.length,
    folds: retained,
    covered_tokens: coveredTokens,
    prior_delivered_tokens: [...priorDeliveredTokens],
    additional_context: combined,
    delivered: false,
  };
}

function mergedRanges(value: unknown, start: number, end: number): number[][] {
  const ranges = Array.isArray(value) ? value.filter((range): range is number[] =>
    Array.isArray(range) && range.length === 2 && range.every(Number.isSafeInteger)) : [];
  ranges.push([start, end]);
  ranges.sort((a, b) => a[0] - b[0]);
  const merged: number[][] = [];
  for (const range of ranges) {
    const last = merged.at(-1);
    if (last && range[0] <= last[1]) last[1] = Math.max(last[1], range[1]);
    else merged.push([...range]);
  }
  return merged;
}

/** Reduce the existing private native journal. Ordinary tools and turn endings
 * preserve continuity. Failed/incomplete deliveries never create a baseline. */
export function updateNativeContextLifecycle(request: JsonObject): JsonObject {
  let state = structuredClone(requireJsonObject(request.state, "native context journal"));
  const event = requireJsonObject(request.event, "native lifecycle event");
  // Native subagent hooks carry the parent session id. They cannot update the
  // root journal; a child's own context must use its separate native session.
  if (typeof event.agent_id === "string" && event.agent_id) return state;
  const session = requireNonEmptyString(event.session_id, "native session id");
  const cwd = requireNonEmptyString(event.cwd, "native workspace");
  const sameSession = state.session_id === session;
  const same = sameSession && state.cwd === cwd;
  const name = event.hook_event_name;
  // A lifecycle boundary revokes this session's wake even if the host
  // spells its workspace differently. Granting reuse still requires the
  // original workspace. Other context receipts keep their own rules below.
  if (sameSession && ["SessionStart", "PreCompact", "PostCompact", "Interrupt"].includes(String(name))) {
    delete state.heartbeat_wake;
  }
  // PostToolUse reports the command's workdir. It can verify selected bytes
  // from this session's current capture, but cannot replace the host workspace.
  const selectedFromToolWorkdir = !same && sameSession && name === "PostToolUse"
    && typeof state.cwd === "string" && state.cwd.length > 0 && request.pages_verified === true;
  if (!same && !selectedFromToolWorkdir) {
    if (name !== "SessionStart") return state;
    state = {session_id: session, cwd};
  }
  const recoveryFile = jsonObject(state.recovery);
  const fileEpochCurrent = recoveryFile?.continuity_basis === "captured_file"
    && jsonObject(recoveryFile.target)?.context_epoch === state.context_epoch;
  const isCompactionBoundary = name === "PreCompact" || name === "PostCompact"
    || (name === "SessionStart" && event.source === "compact");
  // A failed read invalidates continuity, not an independently staged
  // compaction delivery. Never carry transport across a session reset.
  const readReset = same && (name === "PostToolUse" || name === "Interrupt");
  const invalidate = () => {
    delete state.heartbeat_wake;
    // Reset is idempotent while already invalid. Pre/PostCompact and the
    // subsequent SessionStart(compact) therefore do not rotate three epochs.
    if (!state.context_epoch || state.candidate || state.pending || fileEpochCurrent) {
      const previousEpoch = state.context_epoch;
      state.context_epoch = requireNonEmptyString(request.new_epoch, "new native context epoch");
      if (state.context_epoch !== previousEpoch) {
        const handoff = isCompactionBoundary
          ? buildCompactionFoldHandoff(state.semantic_unit_folds, previousEpoch, String(state.context_epoch))
          : null;
        const staged = same && (readReset || isCompactionBoundary)
          ? pendingDelivery(state.compaction_fold_handoff, previousEpoch) : null;
        const next = staged
          ? recoverDelivery(staged, state.semantic_unit_folds, String(state.context_epoch)) : handoff;
        delete state.epoch_prefetch;
        delete state.quiet_turn;
        delete state.semantic_unit_anchors;
        delete state.semantic_unit_folds;
        if (next) state.compaction_fold_handoff = next;
        else delete state.compaction_fold_handoff;
      }
    } else if (isCompactionBoundary && typeof state.context_epoch === "string" && state.context_epoch) {
      const existingHandoff = jsonObject(state.compaction_fold_handoff);
      const sameEpochHandoff = existingHandoff?.target_epoch === state.context_epoch;
      if (!sameEpochHandoff) {
        const handoff = buildCompactionFoldHandoff(
          state.semantic_unit_folds,
          state.context_epoch,
          state.context_epoch,
        );
        if (handoff) state.compaction_fold_handoff = handoff;
      } else if (existingHandoff?.delivered === true) {
        const deliveredTokens = collectDeliveredFoldTokens(existingHandoff);
        const currentFolds = jsonObject(state.semantic_unit_folds);
        const liveFoldTokens = new Set<string>();
        const unseenFolds: JsonObject = {};
        if (currentFolds) {
          for (const [key, rawValue] of Object.entries(currentFolds)) {
            const fold = jsonObject(rawValue);
            if (!fold) continue;
            const token = foldDeliveryToken(key, fold);
            liveFoldTokens.add(token);
            if (!deliveredTokens.has(token)) {
              unseenFolds[key] = rawValue;
            }
          }
        }
        const retainedDeliveredTokens = Array.from(deliveredTokens).filter(token => liveFoldTokens.has(token));
        const nextHandoff = Object.keys(unseenFolds).length > 0
          ? buildCompactionFoldHandoff(
              unseenFolds,
              state.context_epoch,
              state.context_epoch,
              retainedDeliveredTokens,
            )
          : null;
        if (nextHandoff) state.compaction_fold_handoff = nextHandoff;
      }
    } else if (!isCompactionBoundary && !readReset) {
      delete state.compaction_fold_handoff;
    }
    delete state.candidate;
    delete state.pending;
    delete state.active_call; // retire legacy diagnostic-call binding
    delete state.consumed_pointers;
    delete state.confirmed_read_sections;
    delete state.section_reads;
    delete state.selected_resume;
  };
  const applySemanticUnitEventState = () => {
    const rawAnchor = jsonObject(request.semantic_unit_anchor);
    if (rawAnchor && typeof rawAnchor.todo_id === "string" && rawAnchor.todo_id
        && rawAnchor.context_epoch === state.context_epoch) {
      const anchors = jsonObject(state.semantic_unit_anchors) ?? {};
      state.semantic_unit_anchors = {...anchors, [rawAnchor.todo_id]: rawAnchor};
    }
    const rawFold = jsonObject(request.semantic_unit_fold);
    if (rawFold && typeof rawFold.todo_id === "string" && rawFold.todo_id
        && rawFold.context_epoch === state.context_epoch) {
      const folds = jsonObject(state.semantic_unit_folds) ?? {};
      state.semantic_unit_folds = {...folds, [rawFold.todo_id]: rawFold};
    }
  };
  if (name === "SessionStart") {
    // The provider may qualify the native-selected replay source against the
    // completed read checkpoint.
    //  Unknown/replaced/truncated histories still reset.
    const candidate = jsonObject(state.candidate);
    if (same && event.source === "resume" && request.resume_verified === true
        && !state.pending && candidate?.basis === NATIVE_CONTEXT_BASIS
        && candidate.capture_bytes_verified === true) return state;
    const readScope = jsonObject(state.read_scope);
    const selectedResume = jsonObject(state.selected_resume);
    const readScopeCurrent = readScope?.session_id === session && readScope.context_epoch === state.context_epoch;
    const selectedResumeCurrent = readScopeCurrent && typeof selectedResume?.epoch === "string"
      && selectedResume.epoch === state.context_epoch;
    if (same && event.source === "resume" && (fileEpochCurrent || selectedResumeCurrent)) {
      // A selection has its own replay checkpoint, including after a failed
      // full replay leaves the recovery file in the old epoch.
      const previous = jsonObject(state.consumed_pointers);
      const replayed = jsonObject(request.resume_sections);
      const retained = Object.fromEntries(Object.entries(replayed ?? {}).filter(([address, digest]) =>
        typeof digest === "string" && previous?.[address] === digest));
      if (candidate?.native_resume || (state.candidate && !candidate)) {
        // Failed complete replay may conceal compaction. Rotate the file
        // epoch, keeping only the independently verified literal selections.
        invalidate();
      } else {
        // Ordinary resume alone is not compaction or proof of model retention.
        delete state.candidate;
        delete state.pending;
        delete state.active_call;
        delete state.section_reads;
      }
      if (readScopeCurrent && Object.keys(retained).length > 0) {
        // Only the replay-verified sections move to the new epoch. The next
        // projection still matches the rest of the scope and each field's digest.
        state.read_scope = {...readScope, context_epoch: state.context_epoch};
        state.consumed_pointers = retained;
        state.confirmed_read_sections = Object.keys(retained);
        if (selectedResumeCurrent)
          state.selected_resume = {...selectedResume, scope: state.read_scope, epoch: state.context_epoch};
      } else {
        delete state.consumed_pointers;
        delete state.confirmed_read_sections;
        delete state.selected_resume;
      }
      return state;
    }
    invalidate();
    applySemanticUnitEventState();
    return state;
  }
  if (name === "PreCompact" || name === "PostCompact") {
    invalidate();
    applySemanticUnitEventState();
    return state;
  }
  if (name === "Interrupt") {
    if (state.pending) invalidate();
    return state;
  }
  if (name !== "PostToolUse") return state;
  if (same && (request.semantic_unit_anchor !== undefined || request.semantic_unit_fold !== undefined)) {
    applySemanticUnitEventState();
  }
  const wake = jsonObject(state.heartbeat_wake);
  if (same && wake && request.pages_verified === true && Array.isArray(request.pages)) {
    const page = request.pages.map(jsonObject).find(item =>
      item?.schema_version === "heartbeat_agent_input_v1" && item.wake_nonce === wake.nonce
      && jsonObject(item.output_anchor));
    if (page) state.heartbeat_wake = {...wake, output_anchor: page.output_anchor};
  }
  const recovery = jsonObject(state.recovery), pending = jsonObject(state.pending);
  if (!recovery || !jsonObject(recovery.target)) return state;
  const pages = Array.isArray(request.pages) ? request.pages : [];
  // The IO adapter authenticates bodies against journal-pinned capture bytes.
  // Self-reported lengths/digests are not that observation. Older callers and
  // metadata-only journals must establish a new verified full read.
  if (pages.length && request.pages_verified !== true) {
    invalidate();
    return state;
  }
  for (const value of pages) {
    const page = jsonObject(value);
    if (!page || page.schema_version !== "context_capture_page_v1") continue;
    const selected = jsonObject(page.read_sections);
    if (selected) {
      // IO has checked exact selected bytes against this journal's current full
      // source. This is observed tool delivery, never a full-input baseline.
      if (request.pages_verified !== true || page.ok !== true
          || page.source_sha256 !== jsonObject(state.source_recovery)?.sha256) continue;
      const offset = page.offset, total = page.total_bytes, end = page.eof === true ? total : page.next_offset;
      if (!Number.isSafeInteger(total) || Number(total) <= 0 || !Number.isSafeInteger(offset)
          || !Number.isSafeInteger(end) || Number(offset) < 0 || Number(end) <= Number(offset)
          || Number(end) > Number(total) || typeof page.content !== "string"
          || Buffer.byteLength(page.content) !== Number(end) - Number(offset)
          || (page.eof === true && page.next_offset !== null)
          || (page.eof === false && Number(end) >= Number(total)) || typeof page.sha256 !== "string") continue;
      const reads = jsonObject(state.section_reads) ?? {};
      const previous = jsonObject(reads[page.sha256]);
      const ranges = mergedRanges(previous?.ranges, Number(offset), Number(end));
      reads[page.sha256] = {ranges};
      if (ranges.length === 1 && ranges[0][0] === 0 && ranges[0][1] === total) {
        if (jsonObject(state.source_recovery)?.selection_preview === true) {
          // Only a complete, verified preview selection may accompany the
          // next binding. Invalidation or a new capture retires pending.
          const literal = page.selected_pointers;
          const eligible = jsonObject(pending?.full_read_sections);
          if (pending && eligible && Array.isArray(literal)) {
            const covered = Object.entries(eligible).filter(([address]) =>
              literal.some(parent => typeof parent === "string" && (address === parent || address.startsWith(parent + "/"))));
            if (covered.length)
              pending.preview_sections = {...jsonObject(pending.preview_sections), ...Object.fromEntries(covered)};
          }
        } else {
          state.consumed_pointers = {...jsonObject(state.consumed_pointers), ...selected};
          state.confirmed_read_sections = Object.keys(state.consumed_pointers as JsonObject);
        }
        delete reads[page.sha256];
      }
      state.section_reads = reads;
      continue;
    }
    if (selectedFromToolWorkdir || "selection_sha256" in page || "selected_pointers" in page || "list_fields" in page) continue;
    const candidate = jsonObject(state.candidate);
    if (!state.pending && candidate?.capture_sha256 === recovery.sha256
        && candidate?.capture_bytes_verified === true
        && candidate?.target && page.ok === true) continue; // completed-page replay
    if (page.ok !== true) {
      if (pending) invalidate();
      return state;
    }
    const original = page.sha256 === recovery.sha256;
    const wire = pending && page.sha256 === pending.sha256;
    if (!original && !wire) continue; // late page for another immutable capture
    const total = original ? recovery.total_bytes : pending?.total_bytes;
    const offset = page.offset, end = page.eof === true ? total : page.next_offset;
    if (!Number.isSafeInteger(total) || Number(total) <= 0 || page.total_bytes !== total
        || typeof page.eof !== "boolean"
        || !Number.isSafeInteger(offset) || Number(offset) < 0 || !Number.isSafeInteger(end)
        || Number(end) <= Number(offset) || Number(end) > Number(total)
        || typeof page.content !== "string"
        || Buffer.byteLength(page.content, "utf8") !== Number(end) - Number(offset)
        || (page.eof === true && page.next_offset !== null)
        || (page.eof === false && Number(end) >= Number(total))) {
      invalidate();
      return state;
    }
    const reads = jsonObject(state.pending) ?? {target: recovery.target};
    const all = jsonObject(reads.ranges) ?? {};
    const key = String(page.sha256);
    const ranges = mergedRanges(all[key], Number(offset), Number(end));
    all[key] = ranges;
    reads.ranges = all;
    state.pending = reads;
    if (ranges.length !== 1 || ranges[0][0] !== 0 || ranges[0][1] !== total) continue;
    const target = {...requireJsonObject(recovery.target, "capture target"), context_epoch: state.context_epoch};
    state.candidate = {basis: NATIVE_CONTEXT_BASIS, capture_bytes_verified: true, target,
      capture_file: recovery.path, capture_sha256: recovery.sha256,
      ancestry: original ? 0 : pending?.ancestry ?? 0};
    const sections = jsonObject(reads.read_sections);
    if (sections) {
      state.consumed_pointers = {...jsonObject(state.consumed_pointers), ...sections};
      state.confirmed_read_sections = Object.keys(state.consumed_pointers as JsonObject);
    }
    delete state.pending;
  }
  return state;
}
