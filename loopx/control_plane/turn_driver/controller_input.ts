import { readFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { registryAuthoritySourceCheck } from "../coordination/authority_source.ts";
import { EffectRuntimeConflictError, EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { atomicWriteJson, withFileMutationLock } from "../effect_runtime_io.ts";
import { jsonObject, parseJsonSource, parsedSourceNumberTokens, requireNonEmptyString } from "../runtime_decode.ts";
import { interpretTurnJournal } from "./turn_journal.ts";

const schema = "loopx_controller_input_v0";
const inboxSchema = "loopx_controller_input_inbox_v1";
const maxPending = 5;
const maxRetained = 20;

interface Inbox {
  turnKey: string;
  attempt: number;
  entries: JsonObject[];
}

function inboxPath(journalPath: string): string {
  return join(dirname(journalPath), "controller-input", basename(journalPath));
}

async function readInbox(path: string): Promise<Inbox | null> {
  try {
    const record = jsonObject(JSON.parse(await readFile(path, "utf8")));
    const entries = record?.schema_version === schema ? [record]
      : record?.schema_version === inboxSchema && Array.isArray(record.entries) ? record.entries : [];
    if (!record || typeof record.turn_key !== "string" || typeof record.attempt !== "number"
        || !Number.isSafeInteger(record.attempt) || entries.length < 1 || entries.length > maxRetained) {
      throw new EffectRuntimeConflictError("Original Controller inbox is unreadable");
    }
    const rows: JsonObject[] = [];
    const ids = new Set<string>();
    for (const entry of entries) {
      const row = jsonObject(entry);
      if (!row || typeof row.operation_id !== "string" || ids.has(row.operation_id)
          || typeof row.worker_sequence !== "number" || !Number.isSafeInteger(row.worker_sequence)
          || typeof row.text !== "string" || typeof row.received_at !== "string"
          || (row.dispatched !== undefined && row.dispatched !== true)
          || (row.answer !== undefined && (row.dispatched !== true || typeof row.answer !== "string"))) {
        throw new EffectRuntimeConflictError("Original Controller inbox is unreadable");
      }
      ids.add(row.operation_id);
      const {schema_version: _schema, turn_key: _turn, attempt: _attempt, ...fields} = row;
      rows.push(fields);
    }
    return {turnKey: record.turn_key, attempt: record.attempt, entries: rows};
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
}

async function writeInbox(path: string, inbox: Inbox): Promise<void> {
  if (inbox.entries.length === 1) {
    await atomicWriteJson(path, {
      ...inbox.entries[0], schema_version: schema, turn_key: inbox.turnKey, attempt: inbox.attempt,
    });
    return;
  }
  await atomicWriteJson(path, {
    schema_version: inboxSchema, turn_key: inbox.turnKey, attempt: inbox.attempt, entries: inbox.entries,
  });
}

function hasCapacity(entries: JsonObject[]): boolean {
  return entries.length < maxRetained && entries.filter(entry => entry.answer === undefined).length < maxPending;
}

/** Place private operator input beside its original Turn. The journal writer owns the short shared fence. */
export async function queueControllerInput(params: JsonObject): Promise<JsonObject> {
  const runtimeRoot = requireNonEmptyString(params.runtime_root, "runtime_root");
  const goalId = requireNonEmptyString(params.goal_id, "goal_id");
  const agentId = requireNonEmptyString(params.agent_id, "agent_id");
  const turnKey = requireNonEmptyString(params.turn_key, "turn_key");
  const controller = requireNonEmptyString(params.controller_session_id, "controller_session_id");
  const operationId = requireNonEmptyString(params.operation_id, "operation_id");
  const registrySource = jsonObject(params.registry_source);
  const registryPath = requireNonEmptyString(registrySource?.path, "registry_source.path");
  const registryDigest = requireNonEmptyString(registrySource?.sha256, "registry_source.sha256");
  const digest = ENVELOPED_SHA256_PATTERN.test(turnKey) ? turnKey.slice(7) : null;
  const sequence = params.worker_sequence;
  const message = params.text;
  if (!digest || !isAbsolute(runtimeRoot) || runtimeRoot.includes("\0")
    || !isAbsolute(registryPath) || registryPath.includes("\0") || !BARE_SHA256_PATTERN.test(registryDigest)
    || [".", ".."].includes(goalId) || /[/\\\0]/u.test(goalId)
    || !/^[A-Za-z0-9_-]{1,128}$/u.test(operationId) || typeof sequence !== "number"
    || !Number.isSafeInteger(sequence) || sequence < 1
    || typeof message !== "string" || !message.trim() || Buffer.byteLength(message) > 4096) {
    throw new EffectRuntimeRequestError("Invalid original Controller input");
  }
  const path = join(runtimeRoot, "goals", goalId, "turns", `${digest}.json`);
  const inputPath = inboxPath(path);
  const registrySourceCheck = registryAuthoritySourceCheck({
    registry_source: { path: registryPath, sha256: registryDigest },
  }, true);
  const commit = () => withFileMutationLock(path, async () => {
    const parsed = parseJsonSource(await readFile(path, "utf8"));
    const journal = jsonObject(parsed.value);
    if (!journal) throw new EffectRuntimeRequestError("Original Turn journal is invalid");
    const inspected = interpretTurnJournal({
      schema_version: "loopx_turn_journal_interpretation_request_v0",
      journal, goal_id: goalId, agent_id: agentId, turn_key: turnKey,
      source_number_tokens: parsedSourceNumberTokens(journal, parsed.numbers),
    });
    const observation = jsonObject(journal.codex_role_observation);
    if (!inspected.journal_consistent || !observation || jsonObject(observation.sessions)?.controller !== controller
      || jsonObject(jsonObject(journal.plan)?.host)?.codex_role_operator_input !== true) {
      throw new EffectRuntimeConflictError("Original Controller attachment changed");
    }
    const attempt = observation.attempt;
    if (typeof attempt !== "number") throw new EffectRuntimeConflictError("Original Controller attempt is unavailable");
    const input = {worker_sequence: sequence, operation_id: operationId, text: message};
    const receipt = {
      ok: true, schema_version: schema, turn_key: turnKey, attempt: observation.attempt,
      worker_sequence: sequence, operation_id: operationId, queued: true,
    };
    const inbox = await readInbox(inputPath) ?? {turnKey, attempt, entries: []};
    if (inbox.turnKey !== turnKey || inbox.attempt !== attempt) {
      throw new EffectRuntimeConflictError("Original Controller inbox attachment changed");
    }
    const retained = inbox.entries.find(entry => entry.operation_id === operationId);
    if (retained) {
      if (Object.entries(input).every(([field, value]) => retained[field] === value)) {
        return { ...receipt, replayed: true };
      }
      throw new EffectRuntimeConflictError("This Controller operation ID already has different content", "controller_input_occupied");
    }
    const calls = jsonObject(observation.native_calls);
    const worker = jsonObject(calls?.worker);
    if (params.controller_execution_lost === true
      || inspected.journal_status !== "in_progress" || inspected.completed_phases.length !== 0
      || worker?.sequence !== sequence || worker.returned !== false
      || typeof jsonObject(observation.sessions)?.worker !== "string") {
      throw new EffectRuntimeConflictError("Original Worker call changed", "controller_input_worker_changed");
    }
    if (!hasCapacity(inbox.entries)) {
      throw new EffectRuntimeConflictError("Original Controller inbox capacity reached", "controller_input_queue_full");
    }
    inbox.entries.push({...input, received_at: new Date().toISOString()});
    await writeInbox(inputPath, inbox);
    return { ...receipt, replayed: false };
  });
  // Stop takes this same source lock. Keep it through inbox publication even if
  // the submitting CLI disconnects while waiting for the effect to finish.
  return await withFileMutationLock(registryPath, async () => {
    if (!await registrySourceCheck()) {
      throw new EffectRuntimeConflictError("The original Goal changed before Controller input could be queued",
        "controller_input_unavailable");
    }
    return await commit();
  });
}

/** The original executor reserves before native I/O. Lost native results stay reserved. */
export async function advanceControllerInput(params: JsonObject): Promise<JsonObject> {
  const journalPath = requireNonEmptyString(params.journal_path, "journal_path");
  const path = inboxPath(journalPath);
  const turnKey = params.turn_key;
  const answer = params.answer;
  if (!isAbsolute(journalPath) || !/^[a-f0-9]{64}\.json$/u.test(basename(journalPath))
    || turnKey !== `sha256:${basename(journalPath, ".json")}`
    || (answer !== undefined && (typeof answer !== "string" || !answer.trim() || Buffer.byteLength(answer) > 16000))) {
    throw new EffectRuntimeRequestError("Invalid Controller input execution");
  }
  const observed = await readInbox(path);
  if (!observed?.entries.some(entry => entry.worker_sequence === params.worker_sequence && (answer !== undefined || !entry.dispatched))) {
    return {input: null};
  }
  return await withFileMutationLock(journalPath, async () => {
    const inbox = await readInbox(path);
    if (!inbox || inbox.turnKey !== turnKey) return {input: null};
    if (answer === undefined) {
      // A prior, uncertain native call fences later work on the same Controller.
      if (inbox.entries.some(entry => entry.dispatched === true && entry.answer === undefined)) return {input: null};
      const input = inbox.entries.find(entry => entry.worker_sequence === params.worker_sequence && !entry.dispatched);
      if (!input) return {input: null};
      input.dispatched = true;
      await writeInbox(path, inbox);
      return { input: { operation_id: input.operation_id, text: input.text } };
    }
    const input = inbox.entries.find(entry => entry.worker_sequence === params.worker_sequence && entry.operation_id === params.operation_id);
    if (!input || input.dispatched !== true
      || (Object.hasOwn(input, "answer") && input.answer !== answer)) {
      throw new EffectRuntimeConflictError("Controller answer does not match the reserved input");
    }
    if (!Object.hasOwn(input, "answer")) {
      input.answer = answer;
      await writeInbox(path, inbox);
    }
    return { input: null };
  });
}

export async function projectControllerInput(params: JsonObject): Promise<JsonObject> {
  const journalPath = requireNonEmptyString(params.journal_path, "journal_path");
  const inbox = await readInbox(inboxPath(journalPath));
  if (inbox && inbox.turnKey !== params.turn_key) throw new EffectRuntimeConflictError("Original Controller inbox attachment changed");
  const inputs = (inbox?.entries ?? []).map(record => ({
    operation_id: record.operation_id, worker_sequence: record.worker_sequence,
    dispatched: record.dispatched === true,
    ...(params.include_text === true && typeof record.text === "string" ? { text: record.text } : {}),
    ...(typeof record.answer === "string" ? { answer: record.answer } : {}),
  }));
  return {input: inputs[0] ?? null, inputs, has_capacity: hasCapacity(inbox?.entries ?? [])};
}
