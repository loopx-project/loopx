import assert from "node:assert/strict";
import { realpathSync } from "node:fs";
import { createHash } from "node:crypto";
import test from "node:test";

import { createReservation, transitionReservation, type EgmLeaseReadFact } from "../../loopx/control_plane/egm/model.ts";
import {
  controllerEnvironment,
  executeControllerVerification,
  type EgmControllerCommandResult,
  type EgmControllerRunOptions,
} from "../../loopx/control_plane/egm/verification.ts";

const DIGEST = "a".repeat(64);
const OTHER_DIGEST = "b".repeat(64);
const NOW = "2026-12-13T08:00:00.000Z";
const LATER = "2026-12-13T08:01:00.000Z";
const CHECKOUT = "/tmp/egm-checkout";
const SCRATCH = `${realpathSync("/tmp")}/egm-scratch`;
const manifest = {
  checks: [
    {id: "L1", argv: ["python3", "-c", "ast-check"], required: true},
    {id: "L0", argv: ["python3", "-c", "collect-check"], required: true},
    {id: "C1", argv: ["python3", "-m", "pytest"], required: true},
    {id: "C2", argv: ["python3", "-c", "junit-check"], required: true},
  ],
};
const MANIFEST_BYTES = JSON.stringify(manifest);
const MANIFEST_SHA256 = createHash("sha256").update(MANIFEST_BYTES).digest("hex");
const reservationSeed = createReservation({
  reservation_id: "reservation-a",
  goal_id: "goal-a",
  todo_id: "todo-a",
  checkout: {host: DIGEST, storage: DIGEST, canonical_root_id: DIGEST, physical_root_id: OTHER_DIGEST, common_directory_id: DIGEST, repository_id: DIGEST, base_commit: "c".repeat(40)},
  package: {skeleton_version: "skeleton-a", manifest_sha256: MANIFEST_SHA256, snapshot_digest: OTHER_DIGEST},
  readiness: {host_build_id: "host-build-a", bridge_build_id: "bridge-build-a", contract_sha256: DIGEST, p0_reference: "p0-a", runtime_profile: "runtime-profile-a"},
  lease: {goal_id: "goal-a", todo_id: "todo-a", owner: "executor-a", acquisition_operation_id: "lease-acquire:canonical-operation", lease_idempotency_key: "canonical-idempotency-key", lease_epoch: 1},
  prepared_receipt_id: "receipt-a",
  now: NOW,
}, new Map());
const leaseFact: EgmLeaseReadFact = {owner: "executor-a", acquisition_operation_id: "lease-acquire:canonical-operation", lease_idempotency_key: "canonical-idempotency-key", lease_epoch: 1, active: true, expires_at: "2026-12-13T09:00:00.000Z", observed_at: NOW};
const RESERVATION = [
  {kind: "baseline_passed", baseline_reference: "baseline-a", now: NOW},
  {kind: "fill_authorized", grant_id: "grant-a", now: NOW},
  {kind: "submitted", submission_id: "submission-a", now: NOW},
].reduce((value, change) => transitionReservation(value, change as never, {expected_revision: value.revision, lease_fact: leaseFact}), reservationSeed);


function pass(): EgmControllerCommandResult {
  return {status: "passed", exitCode: 0, signal: null, stdout: "diagnostic success text", stderr: "", quiescence: "proven"};
}

function runnerWith(results: EgmControllerCommandResult[] = [], calls: Array<{argv: readonly string[]; options: EgmControllerRunOptions}> = []) {
  return {
    calls,
    async run(argv: readonly string[], options: EgmControllerRunOptions): Promise<EgmControllerCommandResult> {
      calls.push({argv, options});
      return results.shift() ?? pass();
    },
  };
}

function input(runner: ReturnType<typeof runnerWith>) {
  return {
    operation_id: "controller-verification-a",
    reservation_id: RESERVATION.reservation_id,
    grant_id: RESERVATION.grant_id!,
    submission_id: RESERVATION.submission_id!,
    reservation: RESERVATION,
    observe_checkout: async () => ({host: DIGEST, common_directory: DIGEST, worktree: DIGEST, repository: DIGEST}),
    manifest_bytes: MANIFEST_BYTES,
    checkout_root: CHECKOUT,
    scratch_root: SCRATCH,
    base_environment: {
      PATH: "/usr/bin",
      PYTEST_ADDOPTS: "--maxfail=0",
      PYTEST_PLUGINS: "evil",
      PYTHONOPTIMIZE: "2",
      PYTHONPATH: "/checkout",
      PYTHONHOME: "/checkout",
      EGM_VERIFICATION_DIR: "/checkout/.egm",
      EGM_VERIFICATION_PHASE: "pre-review",
      CI: "0",
    } as Record<string, string>,
    input_set_sha256: DIGEST,
    runner,
  };
}

test("executes exact L1, L0 and bare C1 in order without Host checks", async () => {
  const runner = runnerWith();
  const result = await executeControllerVerification(input(runner));
  assert.equal(result.ok, true);
  assert.deepEqual(runner.calls.map((call) => call.argv), [
    ["python3", "-c", "ast-check"],
    ["python3", "-c", "collect-check"],
    ["python3", "-m", "pytest"],
  ]);
  assert.deepEqual(runner.calls.map((call) => call.options.checkId), ["L1", "L0", "C1"]);
  assert.deepEqual(runner.calls.map((call) => call.options.checkOrdinal), [0, 1, 2]);
  for (const call of runner.calls) {
    assert.equal(call.options.cwd, CHECKOUT);
    assert.equal(call.options.phase, "controller-pre-settlement");
    assert.equal(call.options.timeoutMs, 60_000);
    assert.equal(call.options.env.CI, "1");
    assert.equal(call.options.env.PYTEST_DISABLE_PLUGIN_AUTOLOAD, "1");
    assert.equal(call.options.env.PYTHONDONTWRITEBYTECODE, "1");
    assert.equal(call.options.env.PYTHONNOUSERSITE, "1");
    assert.equal(call.options.env.PYTHONPYCACHEPREFIX, SCRATCH);
    for (const key of ["PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONOPTIMIZE", "PYTHONPATH", "PYTHONHOME", "EGM_VERIFICATION_DIR", "EGM_VERIFICATION_PHASE"]) {
      assert.equal(Object.hasOwn(call.options.env, key), false, key);
    }
    assert.equal(Object.hasOwn(call.options, "junitxml"), false);
    assert.equal(Object.hasOwn(call.options, "verificationDir"), false);
  }
  if (result.ok) {
    assert.equal(result.input_set_sha256, DIGEST);
    assert.equal(result.checks.length, 3);
    assert.match(result.evidence_sha256, /^[0-9a-f]{64}$/u);
  }
});

test("first non-pass stops later checks regardless of diagnostic text", async () => {
  for (const [index, failed] of [
    [0, {status: "failed", exitCode: 1, signal: null, stdout: "success", stderr: "", quiescence: "proven"}],
    [1, {status: "passed", exitCode: 1, signal: null, stdout: "success", stderr: "", quiescence: "proven"}],
    [2, {status: "passed", exitCode: 0, signal: "SIGTERM", stdout: "success", stderr: "", quiescence: "proven"}],
  ] as const) {
    const runner = runnerWith(Array.from({length: index}, () => pass()).concat([failed]));
    const result = await executeControllerVerification(input(runner));
    assert.equal(result.ok, false);
    assert.equal(runner.calls.length, index + 1);
    if (!result.ok) assert.equal(result.failed_check, ["L1", "L0", "C1"][index]);
  }
});

test("unknown quiescence stops before the next check", async () => {
  const runner = runnerWith([{...pass(), quiescence: "unknown"}]);
  const result = await executeControllerVerification(input(runner));
  assert.equal(result.ok, false);
  assert.equal(runner.calls.length, 1);
  if (!result.ok) assert.equal(result.reason_code, "quiescence_unknown");
});

test("runner exception is a failed controller check, not a pass", async () => {
  const calls: Array<{argv: readonly string[]; options: EgmControllerRunOptions}> = [];
  const runner = {
    calls,
    async run(argv: readonly string[], options: EgmControllerRunOptions): Promise<EgmControllerCommandResult> {
      calls.push({argv, options});
      throw new Error("spawn failed");
    },
  };
  const result = await executeControllerVerification(input(runner));
  assert.equal(result.ok, false);
  assert.equal(calls.length, 1);
  if (!result.ok) assert.equal(result.reason_code, "runner_error");
});

test("manifest selection rejects missing, duplicate, optional and non-bare C1", async () => {
  const variants = [
    {checks: manifest.checks.filter((check) => check.id !== "L0")},
    {checks: [...manifest.checks, {id: "L0", argv: ["python3"], required: true}]},
    {checks: manifest.checks.map((check) => check.id === "L1" ? {...check, required: false} : check)},
    {checks: manifest.checks.map((check) => check.id === "C1" ? {...check, argv: ["python3", "-m", "pytest", "-q"]} : check)},
  ];
  for (const variant of variants) {
    const runner = runnerWith();
    const result = await executeControllerVerification({...input(runner), manifest_bytes: JSON.stringify(variant)});
    assert.equal(result.ok, false);
    assert.equal(runner.calls.length, 0);
  }
});

test("scratch inside the checkout is rejected before execution", async () => {
  const runner = runnerWith();
  const result = await executeControllerVerification({...input(runner), scratch_root: `${CHECKOUT}/scratch`});
  assert.equal(result.ok, false);
  assert.equal(runner.calls.length, 0);
  if (!result.ok) assert.equal(result.reason_code, "invalid_scratch");
});

test("controller environment strips Host variables and fixes the qualified profile", () => {
  const env = controllerEnvironment({PATH: "/usr/bin", PYTEST_ADDOPTS: "-q", CI: "0"}, CHECKOUT, SCRATCH);
  assert.deepEqual(env, {
    PATH: "/usr/bin",
    CI: "1",
    PYTEST_DISABLE_PLUGIN_AUTOLOAD: "1",
    PYTHONDONTWRITEBYTECODE: "1",
    PYTHONNOUSERSITE: "1",
    PYTHONPYCACHEPREFIX: SCRATCH,
  });
});

test("scratch symlink into the checkout is rejected before execution", async () => {
  const {mkdtempSync, mkdirSync, symlinkSync, rmSync} = await import("node:fs");
  const os = await import("node:os");
  const path = await import("node:path");
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-scratch-link-"));
  try {
    const checkout = path.join(root, "checkout");
    const outside = path.join(root, "outside");
    mkdirSync(checkout);
    mkdirSync(outside);
    const link = path.join(outside, "scratch-link");
    symlinkSync(checkout, link, "dir");
    const runner = runnerWith();
    const result = await executeControllerVerification({...input(runner), checkout_root: checkout, scratch_root: link});
    assert.equal(result.ok, false);
    assert.equal(runner.calls.length, 0);
    if (!result.ok) assert.equal(result.reason_code, "invalid_scratch");
  } finally { rmSync(root, {recursive: true, force: true}); }
});

test("runner environment mutation cannot affect later checks", async () => {
  const calls: Array<{argv: readonly string[]; options: EgmControllerRunOptions}> = [];
  const runner = {
    calls,
    async run(argv: readonly string[], options: EgmControllerRunOptions): Promise<EgmControllerCommandResult> {
      calls.push({argv, options});
      Reflect.set(options.env, "PATH", "/evil");
      Reflect.set(options.env, "PYTEST_ADDOPTS", "-q");
      return pass();
    },
  };
  const result = await executeControllerVerification(input(runner));
  assert.equal(result.ok, true);
  assert.equal(calls[1]!.options.env.PATH, "/usr/bin");
  assert.equal(Object.hasOwn(calls[1]!.options.env, "PYTEST_ADDOPTS"), false);
  assert.equal(calls[2]!.options.env.PATH, "/usr/bin");
});

test("verification evidence is bound to operation and input set", async () => {
  const first = await executeControllerVerification(input(runnerWith()));
  const second = await executeControllerVerification({...input(runnerWith()), input_set_sha256: "c".repeat(64)});
  assert.equal(first.ok, true);
  assert.equal(second.ok, true);
  if (first.ok && second.ok) assert.notEqual(first.evidence_sha256, second.evidence_sha256);
});

test("dot-dot-prefixed child names inside the checkout are rejected", async () => {
  for (const scratch of [`${CHECKOUT}/..scratch`, `${CHECKOUT}/.../scratch`]) {
    const runner = runnerWith();
    const result = await executeControllerVerification({...input(runner), scratch_root: scratch});
    assert.equal(result.ok, false);
    assert.equal(runner.calls.length, 0);
  }
});

test("broken scratch symlink is rejected instead of treated as a missing tail", async () => {
  const {mkdtempSync, mkdirSync, symlinkSync, rmSync} = await import("node:fs");
  const os = await import("node:os");
  const path = await import("node:path");
  const root = mkdtempSync(path.join(os.tmpdir(), "egm-broken-scratch-"));
  try {
    const checkout = path.join(root, "checkout");
    const outside = path.join(root, "outside");
    mkdirSync(checkout);
    mkdirSync(outside);
    const link = path.join(outside, "broken-link");
    symlinkSync(path.join(checkout, "missing-target"), link, "dir");
    const runner = runnerWith();
    const result = await executeControllerVerification({...input(runner), checkout_root: checkout, scratch_root: link});
    assert.equal(result.ok, false);
    assert.equal(runner.calls.length, 0);
  } finally { rmSync(root, {recursive: true, force: true}); }
});
