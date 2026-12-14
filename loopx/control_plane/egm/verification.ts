/** Option-B controller pre-settlement verification.
 *
 * The controller executes exact manifest L1, exact L0 and bare C1 in order.
 * This module does not choose a runtime, install a sandbox, or prove checkout
 * immutability. The caller supplies a qualified runner and validated input set.
 */

import { createHash } from "node:crypto";
import { existsSync, lstatSync, realpathSync } from "node:fs";
import { basename, dirname, isAbsolute, relative, resolve, sep } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { EgmModelError, controllerVerificationBindingSha256, type EgmControllerVerificationReference, type EgmReservation } from "./model.ts";
import { observeLeaseWorktree } from "../work_items/task_lease_workspace.ts";

export const EGM_CONTROLLER_CHECKS = Object.freeze(["L1", "L0", "C1"] as const);
export type EgmControllerCheckId = (typeof EGM_CONTROLLER_CHECKS)[number];

export interface EgmManifestCheck {
  readonly id: string;
  readonly argv: readonly string[];
  readonly required?: boolean;
}

export interface EgmControllerManifest {
  readonly checks: readonly EgmManifestCheck[];
}

export interface EgmControllerCommandResult {
  readonly status: string;
  readonly exitCode: number | null;
  readonly signal: string | null;
  readonly stdout: string;
  readonly stderr: string;
  readonly quiescence: "proven" | "unknown";
}

export interface EgmControllerRunOptions {
  readonly cwd: string;
  readonly env: Readonly<Record<string, string>>;
  readonly timeoutMs: number;
  readonly phase: "controller-pre-settlement";
  readonly checkId: EgmControllerCheckId;
  readonly checkOrdinal: number;
}

export interface EgmControllerCommandRunner {
  run(argv: readonly string[], options: EgmControllerRunOptions): Promise<EgmControllerCommandResult>;
}

export interface EgmControllerCheckEvidence {
  readonly id: EgmControllerCheckId;
  readonly argv_sha256: string;
  readonly status: "passed";
  readonly exit_code: 0;
  readonly signal: null;
  readonly quiescence: "proven";
  readonly stdout_sha256: string;
  readonly stderr_sha256: string;
}

export interface EgmControllerVerificationSuccess extends EgmControllerVerificationReference {
  readonly ok: true;
  readonly checks: readonly EgmControllerCheckEvidence[];
}

export interface EgmControllerVerificationFailure {
  readonly ok: false;
  readonly operation_id: string;
  readonly reason_code: "invalid_manifest" | "invalid_scratch" | "command_failed" | "command_interrupted" | "quiescence_unknown" | "runner_error";
  readonly reason: string;
  readonly failed_check: EgmControllerCheckId | null;
}

export type EgmControllerVerificationResult = EgmControllerVerificationSuccess | EgmControllerVerificationFailure;

const STRIPPED_ENV = Object.freeze([
  "PYTEST_ADDOPTS",
  "PYTEST_PLUGINS",
  "PYTHONOPTIMIZE",
  "PYTHONPATH",
  "PYTHONHOME",
  "EGM_VERIFICATION_DIR",
  "EGM_VERIFICATION_PHASE",
] as const);

const FIXED_ENV = Object.freeze({
  CI: "1",
  PYTEST_DISABLE_PLUGIN_AUTOLOAD: "1",
  PYTHONDONTWRITEBYTECODE: "1",
  PYTHONNOUSERSITE: "1",
} as const);

function fail(code: EgmModelError["code"], message: string): never {
  throw new EgmModelError(code, message);
}

function digest(value: unknown): string {
  return createHash("sha256").update(typeof value === "string" ? value : JSON.stringify(value), "utf8").digest("hex");
}

function boundedOutput(value: string): string {
  const bytes = Buffer.from(value, "utf8");
  return bytes.subarray(0, 64 * 1024).toString("utf8");
}

function selectChecks(manifest: EgmControllerManifest): readonly EgmManifestCheck[] {
  if (!Array.isArray(manifest.checks)) fail("invalid_identity", "manifest.checks must be an array");
  return EGM_CONTROLLER_CHECKS.map((id) => {
    const matches = manifest.checks.filter((check) => check.id === id);
    if (matches.length !== 1) fail("invalid_identity", `controller verification requires exactly one manifest check ${id}`);
    const check = matches[0]!;
    if (check.required !== true) fail("invalid_identity", `controller verification check ${id} must be required`);
    if (!Array.isArray(check.argv) || check.argv.length === 0 || check.argv.some((part) => typeof part !== "string" || part.length === 0 || part.includes("\0"))) {
      fail("invalid_identity", `controller verification check ${id} has invalid argv`);
    }
    return Object.freeze({id, argv: Object.freeze([...check.argv]), required: true});
  });
}

export function assertBareC1(check: EgmManifestCheck): void {
  if (check.id !== "C1" || check.argv.length !== 3 || check.argv[0] !== "python3" || check.argv[1] !== "-m" || check.argv[2] !== "pytest") {
    fail("invalid_identity", "controller C1 must be exactly python3 -m pytest");
  }
}

function canonicalPathForContainment(value: string): string {
  const absolute = resolve(value);
  let current = absolute;
  const suffix: string[] = [];
  for (;;) {
    let info;
    try { info = lstatSync(current); }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
      const parent = dirname(current);
      if (parent === current) throw error;
      suffix.unshift(basename(current));
      current = parent;
      continue;
    }
    if (info.isSymbolicLink()) {
      const real = realpathSync(current);
      return resolve(real, ...suffix);
    }
    const realAncestor = realpathSync(current);
    return resolve(realAncestor, ...suffix);
  }
}

export function controllerEnvironment(
  base: Readonly<Record<string, string | undefined>>,
  checkoutRoot: string,
  scratchRoot: string,
): Record<string, string> {
  const checkout = canonicalPathForContainment(checkoutRoot);
  const scratch = canonicalPathForContainment(scratchRoot);
  const rel = relative(checkout, scratch);
  if (rel === "" || (rel !== ".." && !rel.startsWith(`..${sep}`) && !isAbsolute(rel))) {
    fail("invalid_identity", "controller scratch root must be outside the reserved checkout");
  }
  const env: Record<string, string> = {};
  for (const [key, value] of Object.entries(base)) {
    if (value !== undefined && !STRIPPED_ENV.includes(key as (typeof STRIPPED_ENV)[number])) env[key] = value;
  }
  Object.assign(env, FIXED_ENV, {PYTHONPYCACHEPREFIX: scratch});
  return env;
}

export async function executeControllerVerification(input: {
  readonly operation_id: string;
  readonly reservation_id: string;
  readonly grant_id: string;
  readonly submission_id: string;
  readonly reservation: EgmReservation;
  readonly manifest_bytes: string | Uint8Array;
  readonly checkout_root: string;
  readonly scratch_root: string;
  readonly base_environment: Readonly<Record<string, string | undefined>>;
  readonly input_set_sha256: string;
  readonly runner: EgmControllerCommandRunner;
  readonly observe_checkout?: typeof observeLeaseWorktree;
  readonly timeout_ms?: number;
}): Promise<EgmControllerVerificationResult> {
  if (!/^[A-Za-z0-9_.:-]{1,160}$/u.test(input.operation_id)) {
    return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "operation_id must be a bounded public-safe token", failed_check: null};
  }
  for (const [label, value] of [["reservation_id", input.reservation_id], ["grant_id", input.grant_id], ["submission_id", input.submission_id]] as const) {
    if (!/^[A-Za-z0-9_.:-]{1,160}$/u.test(value)) {
      return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: `${label} must be a bounded public-safe token`, failed_check: null};
    }
  }
  if (input.reservation.reservation_id !== input.reservation_id || input.reservation.grant_id !== input.grant_id || input.reservation.submission_id !== input.submission_id) {
    return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "verification identity does not match the reservation", failed_check: null};
  }
  if (!BARE_SHA256_PATTERN.test(input.input_set_sha256)) {
    return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "input_set_sha256 must be a lowercase SHA-256 digest", failed_check: null};
  }
  let checks: readonly EgmManifestCheck[];
  let env: Record<string, string>;
  try {
    const observed = await (input.observe_checkout ?? observeLeaseWorktree)(input.checkout_root);
    if (observed.host !== input.reservation.checkout.host ||
        observed.common_directory !== input.reservation.checkout.common_directory_id ||
        observed.worktree !== input.reservation.checkout.canonical_root_id ||
        observed.repository !== input.reservation.checkout.repository_id) {
      return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "checkout observation does not match the reservation", failed_check: null};
    }
    const manifestBytes = typeof input.manifest_bytes === "string" ? Buffer.from(input.manifest_bytes, "utf8") : Buffer.from(input.manifest_bytes);
    const manifestSha256 = createHash("sha256").update(manifestBytes).digest("hex");
    if (manifestSha256 !== input.reservation.package.manifest_sha256) {
      return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "manifest bytes do not match the reserved package identity", failed_check: null};
    }
    const parsedManifest = JSON.parse(manifestBytes.toString("utf8")) as JsonObject;
    checks = selectChecks(controllerManifestFromJson(parsedManifest));
    assertBareC1(checks[2]!);
    env = controllerEnvironment(input.base_environment, input.checkout_root, input.scratch_root);
  } catch (error) {
    return {ok: false, operation_id: input.operation_id, reason_code: error instanceof EgmModelError && error.code === "invalid_identity" && error.message.includes("scratch") ? "invalid_scratch" : "invalid_manifest",
      reason: error instanceof Error ? error.message : String(error), failed_check: null};
  }
  const timeoutMs = input.timeout_ms ?? 60_000;
  if (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 600_000) {
    return {ok: false, operation_id: input.operation_id, reason_code: "invalid_manifest", reason: "timeout_ms must be between 1 and 600000", failed_check: null};
  }
  const evidence: EgmControllerCheckEvidence[] = [];
  for (const [index, check] of checks.entries()) {
    const id = check.id as EgmControllerCheckId;
    let result: EgmControllerCommandResult;
    try {
      result = await input.runner.run(check.argv, {
        cwd: resolve(input.checkout_root),
        env: Object.freeze({...env}),
        timeoutMs,
        phase: "controller-pre-settlement",
        checkId: id,
        checkOrdinal: index,
      });
    } catch (error) {
      return {ok: false, operation_id: input.operation_id, reason_code: "runner_error", reason: error instanceof Error ? error.message : String(error), failed_check: id};
    }
    if (result.quiescence !== "proven") {
      return {ok: false, operation_id: input.operation_id, reason_code: "quiescence_unknown", reason: `controller check ${id} did not prove check-local quiescence`, failed_check: id};
    }
    if (result.status !== "passed" || result.exitCode !== 0 || result.signal !== null) {
      return {ok: false, operation_id: input.operation_id, reason_code: result.signal !== null ? "command_interrupted" : "command_failed",
        reason: `controller check ${id} did not pass with exit zero and no signal`, failed_check: id};
    }
    evidence.push(Object.freeze({
      id,
      argv_sha256: digest(check.argv),
      status: "passed",
      exit_code: 0,
      signal: null,
      quiescence: "proven",
      stdout_sha256: digest(boundedOutput(result.stdout)),
      stderr_sha256: digest(boundedOutput(result.stderr)),
    }));
  }
  return Object.freeze({
    ok: true as const,
    operation_id: input.operation_id,
    reservation_id: input.reservation_id,
    grant_id: input.grant_id,
    submission_id: input.submission_id,
    evidence_sha256: digest({
      operation_id: input.operation_id,
      reservation_id: input.reservation_id,
      grant_id: input.grant_id,
      submission_id: input.submission_id,
      input_set_sha256: input.input_set_sha256,
      checks: evidence,
    }),
    input_set_sha256: input.input_set_sha256,
    binding_sha256: controllerVerificationBindingSha256(input.reservation, input.input_set_sha256),
    checks: Object.freeze(evidence),
  });
}

export function controllerManifestFromJson(value: JsonObject): EgmControllerManifest {
  const checks = value.checks;
  if (!Array.isArray(checks)) fail("invalid_identity", "manifest.checks must be an array");
  return {checks: checks as unknown as EgmManifestCheck[]};
}
