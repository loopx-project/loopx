import type { RawEvent } from "@botiverse/oar";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";

export function encodeOarCollection(_key: string, value: unknown): unknown {
  if (value instanceof Map) return Object.fromEntries(value);
  if (value instanceof Set) return [...value];
  return value;
}

// Leave envelope space below the Python client's 16 MiB NDJSON frame limit.
export const OAR_RESPONSE_BUDGET = 16 * 1024 * 1024 - 1024;
export function remainingOarRecordBytes(metadata: object, responseBudget = OAR_RESPONSE_BUDGET): number {
  if (responseBudget === Infinity) return Infinity;
  const available = responseBudget - Buffer.byteLength(JSON.stringify(metadata, encodeOarCollection));
  if (available <= 0) throw new EffectRuntimeRequestError("OAR response metadata or requested projections exceed the response limit", "response_too_large");
  return available;
}

/** A live buffer and its SQLite prefix share one count, byte budget and continuation. */
export function oarRecordPage(rows: Iterable<RawEvent | string>, lastSeq: number, limit: number, maxBytes = Infinity) {
  const records: RawEvent[] = [];
  for (const row of rows) {
    if (Number.isFinite(maxBytes)) {
      const size = Buffer.byteLength(typeof row === "string" ? row : JSON.stringify(row, encodeOarCollection)) + 1;
      if (size > maxBytes) {
        if (records.length) break;
        throw new EffectRuntimeRequestError("One OAR record cannot fit in the requested response", "response_too_large");
      }
      maxBytes -= size;
    }
    records.push(typeof row === "string" ? JSON.parse(row) as RawEvent : row);
    if (records.length >= limit) break;
  }
  const last = records.at(-1);
  return { records, next_after_seq: last && last.seq < lastSeq ? last.seq : null };
}
