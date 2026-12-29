/** Shared field checks for configured criteria and executable tree gates. */
import type {JsonObject} from "../effect_program.ts";
import {AuthorityStoreProtocolError, authorityUnicodeCompare, canonicalAuthorityObject} from "../coordination/authority_store_codec.ts";

export function acceptanceRequire(condition: unknown, message: string): asserts condition {
  if (!condition) throw new AuthorityStoreProtocolError(message);
}
export function acceptanceKeys(value: JsonObject, required: readonly string[], optional: readonly string[] = []): void {
  acceptanceRequire(required.every(key => Object.hasOwn(value, key)) &&
    Object.keys(value).every(key => required.includes(key) || optional.includes(key)), "acceptance fields are missing or unsupported");
}
export function acceptanceText(value: unknown, label: string, limit = 4096): string {
  acceptanceRequire(typeof value === "string" && value.trim().length > 0 &&
    value.length <= limit && !value.includes("\0"), `${label} must be nonempty bounded text`);
  return value.trim();
}
export function list(value: unknown, label: string, max: number, min = 0): unknown[] {
  acceptanceRequire(Array.isArray(value) && value.length >= min && value.length <= max, `${label} has invalid size`);
  return value;
}
export function unique(values: string[], label: string): string[] {
  acceptanceRequire(new Set(values).size === values.length, `${label} contains duplicate identifiers`);
  return values.sort(authorityUnicodeCompare);
}

/** Explicit file pins only. The host checks repository containment and bytes
 * before/after execution; pins do not attest transitive imports or dependencies. */
export function validationFiles(value: unknown): {path: string; sha256: string}[] {
  const files = list(value, "validation files", 16).map(value => {
    const file = canonicalAuthorityObject(value, "validation file");
    acceptanceKeys(file, ["path", "sha256"]);
    const path = validationPath(file.path);
    acceptanceRequire(typeof file.sha256 === "string" && /^[a-fA-F0-9]{64}$/.test(file.sha256),
      "validation file sha256 must contain exactly 64 hexadecimal characters");
    return {path, sha256: file.sha256.toLowerCase()};
  });
  unique(files.map(file => file.path), "validation file paths");
  return files.sort((left, right) => authorityUnicodeCompare(left.path, right.path));
}

function validationPath(value: unknown): string {
  const path = acceptanceText(value, "validation file path", 1024);
  acceptanceRequire(path === value && /^[A-Za-z0-9._-]+(?:\/[A-Za-z0-9._-]+)*$/.test(path) &&
    path.split("/").every(part => part !== "." && part !== ".."),
    "validation file path must be repository-relative with safe path segments; absolute paths, backslashes and dot segments are forbidden");
  return path;
}

export interface LeafFiles extends JsonObject {
  validation_files?: ReturnType<typeof validationFiles>;
  snapshot_inputs?: string[];
}

export function leafFiles(raw: JsonObject): LeafFiles {
  const files = raw.validation_files === undefined ? [] : validationFiles(raw.validation_files);
  const inputs = raw.snapshot_inputs === undefined ? [] :
    list(raw.snapshot_inputs, "snapshot inputs", 16).map(validationPath);
  if (inputs.length) {
    acceptanceRequire(files.length > 0, "snapshot inputs require pinned validation files");
    unique([...files.map(f => f.path), ...inputs], "snapshot paths");
    return {validation_files: files, snapshot_inputs: inputs.sort(authorityUnicodeCompare)};
  }
  return files.length ? {validation_files: files} : {};
}
