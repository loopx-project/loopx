/** Recovery identity for qualified external returns, retained outside the runtime backup. */
import {createHash, randomUUID} from "node:crypto";
import {isAbsolute, join, resolve, relative, sep} from "node:path";
import {constants} from "node:fs";
import {lstat, open} from "node:fs/promises";
import type {JsonObject} from "../effect_program.ts";
import {atomicWriteJson, withFileMutationLock} from "../effect_runtime_io.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {canonicalAuthorityJson} from "../coordination/authority_store_codec.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {returnMessageId} from "./result_publication.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";

export const WITNESS_UNAVAILABLE = "return_recovery_evidence_unavailable";

function invalid(): never { throw new EffectRuntimeRequestError(WITNESS_UNAVAILABLE); }

export async function returnWitnessPath(request: JsonObject): Promise<string> {
  const runtime = requireNonEmptyString(request.runtime_root, "runtime root");
  const directory = requireNonEmptyString(request.witness_directory, "return witness directory");
  if (!isAbsolute(runtime) || !isAbsolute(directory)) invalid();
  const id = requireNonEmptyString(request.request_id, "return request");
  const key = requireNonEmptyString(request.result_key, "return result key");
  if (!BARE_SHA256_PATTERN.test(id) || !/^(decision|conclusion)(-[0-9]{8})?$/.test(key)) invalid();
  // The same business return must find its witness even under a relocated runtime.
  const folder = join(directory, id.slice(0, 2));
  const delta = relative(resolve(runtime), resolve(folder));
  if (!(isAbsolute(delta) || delta === ".." || delta.startsWith(".." + sep))) invalid();
  const file = join(folder, returnMessageId(id, key) + ".json");
  for (const path of [folder, file]) {
    try { if ((await lstat(path)).isSymbolicLink()) invalid(); }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error; }
  }
  return file;
}

function digestOf(value: unknown): string {
  return createHash("sha256").update(JSON.stringify(canonicalAuthorityJson(value))).digest("hex");
}

export async function saveReturnWitness(path: string, record: JsonObject, state: JsonObject): Promise<void> {
  await atomicWriteJson(path, {...record, state, state_digest: digestOf(state)});
}

export function publicationDigest(reply: JsonObject, route: JsonObject): string {
  const {created_at, return_witness_id, ...result} = reply;
  const target = Object.fromEntries(["request_id","goal_ref","goal_id","agent_id","source_id","session_id","client_turn_id","channel_id"]
    .filter(k => Object.hasOwn(route, k)).map(k => [k, route[k]]));
  return digestOf([target, result]);
}

export async function readReturnRecord(path: string, absent: JsonObject | null = null): Promise<JsonObject | null> {
  try {
    const file = await open(path, constants.O_RDONLY | (constants.O_NONBLOCK ?? 0));
    try {
      const metadata = await file.stat();
      if (!metadata.isFile() || metadata.size > 128000) {
        throw new EffectRuntimeRequestError("manager context record too large or not regular");
      }
      const bytes = Buffer.alloc(Math.min(metadata.size + 1, 128001));
      let length = 0;
      while (length < bytes.length) {
        const read = await file.read(bytes, length, bytes.length - length, null);
        if (!read.bytesRead) break;
        length += read.bytesRead;
      }
      if (length > 128000) throw new EffectRuntimeRequestError("manager context record too large");
      const text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes.subarray(0, length));
      return requireJsonObject(JSON.parse(text), "manager context record");
    } finally { await file.close(); }
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return absent;
    throw error;
  }
}

export async function readReturnWitness(path: string, digest: string): Promise<JsonObject | null> {
  const witness = await readReturnRecord(path);
  if (!witness) return null;
  if (witness.schema_version !== "manager_return_witness_v1" || witness.publication_digest !== digest ||
      typeof witness.id !== "string" || !/^[a-f0-9]{32}$/.test(witness.id)) invalid();
  const state = requireJsonObject(witness.state, "witness delivery state");
  if (Object.keys(state).length && (typeof state.return_witness_revision !== "number" ||
      !Number.isSafeInteger(state.return_witness_revision) || state.return_witness_revision < 1)) invalid();
  if (witness.state_digest !== digestOf(state)) invalid();
  return witness;
}

export async function enrollReturnWitness(request: JsonObject): Promise<JsonObject> {
  const path = await returnWitnessPath(request);
  const digest = publicationDigest(requireJsonObject(request.result, "result"), requireJsonObject(request.route, "route"));
  return withFileMutationLock(path, async () => {
    const existing = await readReturnWitness(path, digest);
    if (existing) return {id: existing.id};
    const id = randomUUID().replaceAll("-", "");
    await saveReturnWitness(path, {schema_version: "manager_return_witness_v1", id, publication_digest: digest}, {});
    return {id};
  });
}
