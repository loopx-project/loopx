/** Canonical clock-stripped observation hashing shared by Managed and Steward watches. */
import { createHash } from "node:crypto";
import type { JsonObject } from "../runtime_decode.ts";

export function monitorObservation(facts: unknown, previousHash: unknown): JsonObject {
  // These are diagnostic projection clocks, not source event timestamps.
  const clocks = new Set(["snapshot_id", "portfolio_snapshot_id", "collected_at",
    "collection_completed_at", "generated_at", "evaluated_at", "age_seconds"]);
  function canonical(value: unknown): unknown {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === "object") return Object.fromEntries(Object.entries(value)
      .filter(([key]) => !clocks.has(key)).sort(([a], [b]) => a.localeCompare(b))
      .map(([key, item]) => [key, canonical(item)]));
    return value;
  }
  const resultHash = "sha256:" + createHash("sha256").update(JSON.stringify(canonical(facts))).digest("hex");
  return {result_hash: resultHash, material_change: previousHash != null && previousHash !== resultHash};
}

