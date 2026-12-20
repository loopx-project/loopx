/** Stable operation and template identities across Python and TypeScript. */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {createHash} from "node:crypto";
import {pythonCanonicalJsonDumps} from "../python_canonical_json.ts";

export function reviewDigest(value: unknown): string {
  return createHash("sha256").update(pythonCanonicalJsonDumps(value)).digest("hex");
}

export function check(ok: unknown, message: string): asserts ok {
  if (!ok) throw new EffectRuntimeRequestError(message);
}
