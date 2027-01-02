import { createHash, type Hash } from "node:crypto";

import type { JsonObject } from "../effect_program.ts";
import { AuthorityStoreProtocolError } from "../effect_runtime_errors.ts";
import type { AuthorityStoreCommit } from "./authority_store.ts";

export { AuthorityStoreProtocolError };

export function isAuthorityJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function authorityUnicodeCompare(left: string, right: string): number {
  // Walk code points without allocating two arrays for every sort comparison.
  // JS's default sort compares UTF-16 units, which would change persisted
  // revisions for supplementary characters relative to BMP characters.
  let leftIndex = 0, rightIndex = 0;
  while (leftIndex < left.length && rightIndex < right.length) {
    const leftPoint = left.codePointAt(leftIndex)!;
    const rightPoint = right.codePointAt(rightIndex)!;
    if (leftPoint !== rightPoint) return leftPoint - rightPoint;
    leftIndex += leftPoint > 0xffff ? 2 : 1;
    rightIndex += rightPoint > 0xffff ? 2 : 1;
  }
  return leftIndex < left.length ? 1 : rightIndex < right.length ? -1 : 0;
}

export function hasExactAuthorityKeys(
  value: JsonObject,
  keys: readonly string[],
): boolean {
  const actual = Object.keys(value).sort(authorityUnicodeCompare);
  const expected = [...keys].sort(authorityUnicodeCompare);
  return actual.length === expected.length &&
    actual.every((key, index) => key === expected[index]);
}

export function requireAuthorityStoreId(value: unknown, name: string): string {
  if (typeof value !== "string" || value.trim() !== value || value.length === 0) {
    throw new AuthorityStoreProtocolError(`${name} must be a non-empty trimmed string`);
  }
  return value;
}

export function optionalAuthorityString(value: unknown, label: string): string | null {
  if (value === null || value === undefined || value === "") return null;
  if (typeof value !== "string") {
    throw new AuthorityStoreProtocolError(`${label} must be a string or null`);
  }
  return value;
}

export function optionalAuthoritySafeInteger(value: unknown, label: string): number | null {
  if (value === null || value === undefined) return null;
  if (!Number.isSafeInteger(value) || Number(value) < 0) {
    throw new AuthorityStoreProtocolError(`${label} must be a non-negative safe integer or null`);
  }
  return Number(value);
}

export function requireAuthorityBoolean(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new AuthorityStoreProtocolError(`${label} must be a boolean`);
  }
  return value;
}

export function optionalAuthorityBoolean(value: unknown, label: string): boolean | null {
  if (value === null || value === undefined) return null;
  return requireAuthorityBoolean(value, label);
}

export function requireAuthorityDate(value: unknown, label: string): Date {
  if (!(value instanceof Date) || Number.isNaN(value.valueOf())) {
    throw new AuthorityStoreProtocolError(`${label} must be a valid Date`);
  }
  return value;
}

export function requireAuthorityLiteral<T extends string>(
  value: unknown,
  values: readonly T[],
  label: string,
): T {
  if (typeof value !== "string" || !values.includes(value as T)) {
    throw new AuthorityStoreProtocolError(`${label} must be one of: ${values.join(", ")}`);
  }
  return value as T;
}

export function uniqueAuthorityStoreIds(value: readonly string[], label: string): string[] {
  if (!Array.isArray(value)) {
    throw new AuthorityStoreProtocolError(`${label} must be an array`);
  }
  const values = value.map((item, index) => requireAuthorityStoreId(item, `${label}[${index}]`));
  if (new Set(values).size !== values.length) {
    throw new AuthorityStoreProtocolError(`${label} must contain unique ids`);
  }
  return values;
}

export function canonicalAuthorityJson(
  value: unknown,
  stack = new Set<object>(),
): unknown {
  return cloneAuthorityJson(value, stack, true);
}

/** Own JSON containers without copying immutable primitives or reordering keys. */
export function copyAuthorityJson(value: unknown): unknown {
  return cloneAuthorityJson(value, new Set<object>(), false);
}

function cloneAuthorityJson(value: unknown, stack: Set<object>, canonicalKeys: boolean): unknown {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return value;
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new AuthorityStoreProtocolError("JSON numbers must be finite");
    }
    return value;
  }
  if (Array.isArray(value)) {
    if (stack.has(value)) throw new AuthorityStoreProtocolError("JSON value must be acyclic");
    stack.add(value);
    try {
      if (canonicalKeys) return value.map((item) => cloneAuthorityJson(item, stack, true));
      const copy: unknown[] = Array(value.length);
      for (const key of Object.keys(value)) Object.defineProperty(copy, key, {
        value: cloneAuthorityJson(Reflect.get(value, key), stack, false),
        writable: true, enumerable: true, configurable: true,
      });
      return copy;
    } finally {
      stack.delete(value);
    }
  }
  if (!isAuthorityJsonObject(value)) {
    throw new AuthorityStoreProtocolError("value must be strict JSON");
  }
  const prototype = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null) {
    throw new AuthorityStoreProtocolError("JSON objects must be plain objects");
  }
  if (stack.has(value)) throw new AuthorityStoreProtocolError("JSON value must be acyclic");
  stack.add(value);
  try {
    const keys = Object.keys(value);
    if (canonicalKeys && keys.length > 1) {
      keys.sort(authorityUnicodeCompare);
    }
    // Fill without inherited setters (including __proto__), then normalize
    // to an ordinary object. Avoids intermediate per-field tuple arrays.
    const copy: JsonObject = Object.create(null);
    for (const key of keys) {
      copy[key] = cloneAuthorityJson(value[key], stack, canonicalKeys);
    }
    return Object.setPrototypeOf(copy, Object.prototype);
  } finally {
    stack.delete(value);
  }
}

export function canonicalAuthorityObject(value: unknown, name: string): JsonObject {
  if (!isAuthorityJsonObject(value)) {
    throw new AuthorityStoreProtocolError(`${name} must be an object`);
  }
  return canonicalAuthorityJson(value) as JsonObject;
}

export function canonicalAuthorityObjectList(
  value: unknown,
  name: string,
): JsonObject[] {
  if (!Array.isArray(value)) {
    throw new AuthorityStoreProtocolError(`${name} must be an array`);
  }
  const objects: JsonObject[] = [];
  // Validate every persisted slot: map skips holes that JSON encodes as null.
  for (let index = 0; index < value.length; index++) {
    objects.push(canonicalAuthorityObject(value[index], `${name}[${index}]`));
  }
  return objects;
}

/** Single-pass zero-allocation check restricted to freshly `JSON.parse()`d,
 * parser-owned JSON trees (guaranteed own data properties, no getters/Proxies).
 * Proves `JSON.stringify(value)` is byte-identical to
 * `JSON.stringify(canonicalAuthorityJson(value))`. */
export function isCanonicalParsedAuthorityJson(value: unknown, stack?: Set<object>): boolean {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return true;
  }
  if (typeof value === "number") {
    return Number.isFinite(value);
  }
  if (typeof value !== "object") {
    return false;
  }
  if (Array.isArray(value)) {
    const seen = stack ?? new Set<object>();
    if (seen.has(value)) return false;
    seen.add(value);
    try {
      for (let index = 0; index < value.length; index++) {
        if (!(index in value)) return false;
        if (!isCanonicalParsedAuthorityJson(value[index], seen)) return false;
      }
      return true;
    } finally {
      seen.delete(value);
    }
  }
  if (Object.getPrototypeOf(value) !== Object.prototype) {
    return false;
  }
  const record = value as Record<string, unknown>;
  if (typeof record.toJSON === "function") {
    return false;
  }
  const seen = stack ?? new Set<object>();
  if (seen.has(value)) return false;
  seen.add(value);
  try {
    const keys = Object.keys(record);
    for (let index = 0; index < keys.length; index++) {
      const key = keys[index]!;
      if (key === "__proto__") return false;
      if (index > 0 && authorityUnicodeCompare(keys[index - 1]!, key) > 0) {
        return false;
      }
      if (!isCanonicalParsedAuthorityJson(record[key], seen)) return false;
    }
    return true;
  } finally {
    seen.delete(value);
  }
}

function isJsArrayIndexKey(key: string): boolean {
  const length = key.length;
  if (length === 0 || length > 10) return false;
  const first = key.charCodeAt(0);
  if (first < 48 || first > 57) return false;
  if (first === 48) return length === 1;
  let numeric = first - 48;
  for (let index = 1; index < length; index++) {
    const code = key.charCodeAt(index);
    if (code < 48 || code > 57) return false;
    numeric = numeric * 10 + (code - 48);
  }
  return numeric < 4294967295;
}

function canonicalEmissionKeys(keys: readonly string[]): string[] {
  const indexKeys: string[] = [];
  const stringKeys: string[] = [];
  for (const key of keys) {
    if (isJsArrayIndexKey(key)) indexKeys.push(key);
    else stringKeys.push(key);
  }
  indexKeys.sort((left, right) => Number(left) - Number(right));
  stringKeys.sort(authorityUnicodeCompare);
  return [...indexKeys, ...stringKeys];
}

const NEEDS_JSON_ESCAPE_RE = /["\\\x00-\x1f\ud800-\udfff]/;

function quoteCanonicalJsonString(value: string): string {
  return NEEDS_JSON_ESCAPE_RE.test(value) ? JSON.stringify(value) : `"${value}"`;
}

function stringifyCanonicalAuthorityJson(
  value: unknown,
  stack: Set<object>,
): string {
  if (value === null) return "null";
  if (typeof value === "string") return quoteCanonicalJsonString(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new AuthorityStoreProtocolError("JSON numbers must be finite");
    }
    return String(value);
  }
  if (Array.isArray(value)) {
    if (stack.has(value)) throw new AuthorityStoreProtocolError("JSON value must be acyclic");
    stack.add(value);
    try {
      const length = value.length;
      let out = "[";
      for (let index = 0; index < length; index++) {
        if (index > 0) out += ",";
        out += (index in value)
          ? stringifyCanonicalAuthorityJson(value[index], stack)
          : "null";
      }
      return out + "]";
    } finally {
      stack.delete(value);
    }
  }
  if (!isAuthorityJsonObject(value)) {
    throw new AuthorityStoreProtocolError("value must be strict JSON");
  }
  const prototype = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null) {
    throw new AuthorityStoreProtocolError("JSON objects must be plain objects");
  }
  if (stack.has(value)) throw new AuthorityStoreProtocolError("JSON value must be acyclic");
  stack.add(value);
  try {
    const ownedKeys = Object.keys(value);
    if (ownedKeys.length === 0) return "{}";
    if (!ownedKeys.some(isJsArrayIndexKey)) {
      const keys = ownedKeys.length > 1 ? ownedKeys.sort(authorityUnicodeCompare) : ownedKeys;
      let out = "{";
      for (let index = 0; index < keys.length; index++) {
        const key = keys[index]!;
        out += (index > 0 ? "," : "") +
          quoteCanonicalJsonString(key) + ":" +
          stringifyCanonicalAuthorityJson(value[key], stack);
      }
      return out + "}";
    }
    // Match canonicalAuthorityJson's legacy evaluation order: getters run in
    // Unicode key order, while JSON.stringify emits array-index keys first.
    const readKeys = [...ownedKeys].sort(authorityUnicodeCompare);
    const values = new Map<string, unknown>();
    for (const key of readKeys) values.set(key, value[key]);
    const emissionKeys = canonicalEmissionKeys(readKeys);
    let out = "{";
    for (let index = 0; index < emissionKeys.length; index++) {
      const key = emissionKeys[index]!;
      out += (index > 0 ? "," : "") +
        quoteCanonicalJsonString(key) + ":" +
        stringifyCanonicalAuthorityJson(values.get(key), stack);
    }
    return out + "}";
  } finally {
    stack.delete(value);
  }
}

export function canonicalAuthorityBytes(value: unknown): Buffer {
  return Buffer.from(stringifyCanonicalAuthorityJson(value, new Set<object>()), "utf8");
}

export function canonicalAuthoritySha256(value: unknown): string {
  return createHash("sha256")
    .update(stringifyCanonicalAuthorityJson(value, new Set<object>()), "utf8")
    .digest("hex");
}

/**
 * Hash a commit envelope when the caller already owns the canonicalized
 * `next_projection` bytes or stream, avoiding a duplicate full-tree clone.
 */
export function hashCanonicalCommitEnvelope(
  fields: Omit<AuthorityStoreCommit, "next_projection">,
  writeProjection: (hash: Hash) => void,
): string {
  const envelope = canonicalAuthorityObject({...fields, next_projection: null}, "commit proof");
  const keys = Object.keys(envelope), split = keys.indexOf("next_projection");
  const field = (key: string) => JSON.stringify(key) + ":" + JSON.stringify(envelope[key]);
  const before = keys.slice(0, split).map(field), after = keys.slice(split + 1).map(field);
  const hash = createHash("sha256").update("{" + (before.length ? before.join(",") + "," : "") + '"next_projection":');
  writeProjection(hash);
  return hash.update((after.length ? "," + after.join(",") : "") + "}").digest("hex");
}

export function parseAuthorityCursor(value: string | null): bigint {
  if (value === null) return 0n;
  if (typeof value !== "string" || !/^[1-9]\d*$/.test(value)) {
    throw new AuthorityStoreProtocolError("provider cursor is invalid");
  }
  return BigInt(value);
}

export function normalizeAuthorityStoreCommit(
  commit: AuthorityStoreCommit,
): AuthorityStoreCommit {
  const expectedRevision = commit.expected_provider_revision;
  if (
    expectedRevision !== null &&
    (typeof expectedRevision !== "string" || expectedRevision.length === 0)
  ) {
    throw new AuthorityStoreProtocolError("expected provider revision is invalid");
  }
  const operationId = requireAuthorityStoreId(commit.operation_id, "operation id");
  // SQLite binds this key as UTF-8 TEXT. A lone surrogate would become
  // U+FFFD while the JSON commit proof still names the original key.
  if (/\p{Surrogate}/u.test(operationId)) {
    throw new AuthorityStoreProtocolError("operation id contains an unpaired surrogate");
  }
  return {
    expected_provider_revision: expectedRevision,
    operation_id: operationId,
    events: canonicalAuthorityObjectList(commit.events, "events"),
    next_projection: canonicalAuthorityObject(commit.next_projection, "projection"),
    receipts: canonicalAuthorityObjectList(commit.receipts, "receipts"),
  };
}
