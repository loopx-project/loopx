/**
 * Domain-neutral lock-free executable runner for Goal `AcceptanceTree` nodes:
 *
 * 1. `GateNode` execution (`check_argv` + required manifest verification for sealed leaves):
 *    - Spawns `check_argv` directly without shell interpolation (`shell: false`),
 *      bounded by `gate.timeout_seconds` inside `workspace_root`.
 *    - When `gate.threshold !== null`, parses structured JSON (`{"observed_value": N}` /
 *      `{"value": N}`) or the trailing finite numeric token from stdout; missing numeric
 *      output fails closed (`missing_observed_value:<gate_id>`).
 *    - Verifies out-of-tree sealed holdout manifests for every selected seal so any changed or
 *      writable holdout deterministically fails the gate before metric evaluation.
 *
 * 2. `MetricNode` execution (`measure_argv` + Turn-0 Dual-Probe Auto-`paired_abba` Escalation):
 *    - Spawns `measure_argv` (`shell: false`, bounded by `metric.timeout_seconds`).
 *    - With a distinct baseline, compare entrypoint bytes around each ABBA
 *      sample. Without one, high variance requests a future paired run.
 */

import { spawn } from "node:child_process";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import { createHash } from "node:crypto";
import { isPythonInterpreterName } from "./acceptance_oracle.ts";
import { createReadStream, existsSync, readFileSync, realpathSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  probeMetricVariance,
  runPairedAbbaLeaf,
  verifyOutOfTreeSealedHoldout,
  type OutOfTreeSealedHoldoutManifest,
} from "../verify_tree/leaf_runner.ts";
import {
  repeatedBlockedMetrics,
  type AcceptanceTreeState,
  type AcceptanceTreeEvaluationInput,
  AcceptanceTreeValidationError,
  type GateNode,
  type MetricNode,
  type MetricRunnerStrategy,
} from "./acceptance_tree.ts";

import {batchVerifier, requireLeafFiles, withLeafSnapshot} from "./acceptance_snapshot.ts";

const MAX_CAPTURE_BYTES = 65_536;

export interface SpawnedCommandOutcome {
  readonly exitCode: number | null;
  readonly timedOut: boolean;
  readonly stdout: string;
  readonly stderr: string;
  readonly spawnError: string | null;
}

export async function runBoundedArgv(options: {
  readonly argv: readonly string[];
  readonly cwd: string;
  readonly timeoutSeconds: number;
  readonly env?: NodeJS.ProcessEnv;
}): Promise<SpawnedCommandOutcome> {
  const [cmd, ...args] = options.argv;
  if (!cmd) {
    return {
      exitCode: null,
      timedOut: false,
      stdout: "",
      stderr: "",
      spawnError: "empty_argv",
    };
  }
  return new Promise<SpawnedCommandOutcome>((resolve) => {
    let stdout = "";
    let stderr = "";
    let timedOut = false;
    let settled = false;

    const finish = (outcome: SpawnedCommandOutcome): void => {
      if (settled) return;
      settled = true;
      resolve(outcome);
    };

    const child = spawn(cmd, args, {
      cwd: options.cwd,
      shell: false,
      stdio: ["ignore", "pipe", "pipe"],
      env: options.env ?? process.env,
    });

    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGKILL");
    }, Math.max(1, options.timeoutSeconds) * 1000);

    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => {
      if (stdout.length < MAX_CAPTURE_BYTES) {
        stdout += chunk.slice(0, MAX_CAPTURE_BYTES - stdout.length);
      }
    });

    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => {
      if (stderr.length < MAX_CAPTURE_BYTES) {
        stderr += chunk.slice(0, MAX_CAPTURE_BYTES - stderr.length);
      }
    });

    child.on("error", (err: NodeJS.ErrnoException) => {
      clearTimeout(timer);
      finish({
        exitCode: null,
        timedOut,
        stdout,
        stderr,
        spawnError: err.code ?? err.name ?? "spawn_error",
      });
    });

    child.on("close", (code) => {
      clearTimeout(timer);
      finish({
        exitCode: timedOut ? null : code,
        timedOut,
        stdout,
        stderr,
        spawnError: null,
      });
    });
  });
}

/**
 * Extracts a numeric measurement from command stdout:
 * 1. If stdout (or its last non-empty line) is JSON containing finite `observed_value` or `value`, uses it.
 * 2. Otherwise parses the last finite numeric token on stdout.
 */
export function parseNumericStdoutValue(stdout: string): number | null {
  const trimmed = stdout.trim();
  if (!trimmed) return null;

  const candidates = [trimmed];
  const lines = trimmed
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length > 1) {
    candidates.push(lines.at(-1)!);
  }

  for (const cand of candidates) {
    if (cand.startsWith("{") && cand.endsWith("}")) {
      try {
        const parsed = JSON.parse(cand) as Record<string, unknown>;
        for (const key of ["observed_value", "value", "metric_value", "score"]) {
          const val = parsed[key];
          if (typeof val === "number" && Number.isFinite(val)) {
            return val;
          }
        }
      } catch {
        // Fall through to numeric token extraction
      }
    }
  }

  const numberMatches = [
    ...trimmed.matchAll(/[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g),
  ];
  for (let idx = numberMatches.length - 1; idx >= 0; idx -= 1) {
    const parsed = Number(numberMatches[idx]![0]);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return null;
}

export interface RunAcceptanceTreeLeavesOptions {
  readonly tree: AcceptanceTreeState;
  readonly workspaceRoot: string;
  readonly baselineWorkspaceRoot?: string | null;
  readonly candidateRef: string;
  readonly gateIds?: readonly string[];
  readonly metricIds?: readonly string[];
  readonly sealedHoldoutManifests?: Readonly<Record<string, OutOfTreeSealedHoldoutManifest>>;
  readonly abbaRounds?: number;
}

export interface ExecutedGateReceipt {
  readonly snapshot_sha256?: string;
  readonly gate_id: string;
  readonly passed: boolean;
  readonly candidate_ref: string;
  readonly observed_value?: number | null;
  readonly counterexample_ref?: string | null;
}

export interface ExecutedMetricReceipt {
  readonly snapshot_sha256?: string;
  readonly measurement_program_digest?: string;
  readonly metric_id: string;
  readonly candidate_ref: string;
  readonly value: number;
  readonly relative_variance: number | null;
  readonly runner_strategy: MetricRunnerStrategy;
}

export interface RunAcceptanceTreeLeavesResult {
  readonly candidate_ref: string;
  readonly gate_results: ExecutedGateReceipt[];
  readonly metric_readings: ExecutedMetricReceipt[];
  readonly executed_gate_ids: string[];
  readonly executed_metric_ids: string[];
  readonly skipped_gate_ids: string[];
  readonly skipped_metric_ids: string[];
}

type SealedLeaf = Pick<GateNode, "id" | "sealed_holdout_ref">;

// Resolve each selected leaf separately, even when multiple leaves share a
// digest. Recheck the exact manifests before returning any observations.
function holdoutChecks(options: RunAcceptanceTreeLeavesOptions) {
  const checked = new Map<OutOfTreeSealedHoldoutManifest, boolean>();
  function verify(leaf: SealedLeaf): boolean {
    const ref = leaf.sealed_holdout_ref;
    if (ref === null) return true;
    const manifests = options.sealedHoldoutManifests;
    const manifest = manifests?.[leaf.id] ?? manifests?.[ref];
    if (!manifest) throw new Error(`Missing sealed holdout manifest for ${leaf.id}`);
    if (manifest.seal_digest !== ref) return false;
    if (!checked.has(manifest)) {
      checked.set(manifest, verifyOutOfTreeSealedHoldout(manifest, options.workspaceRoot).ok);
    }
    return checked.get(manifest) === true;
  }
  function finish() {
    for (const [manifest, valid] of checked) {
      if (valid && !verifyOutOfTreeSealedHoldout(manifest, options.workspaceRoot).ok) {
        throw new Error("Sealed holdout changed during acceptance execution");
      }
    }
  }
  return {verify, finish};
}

async function runSingleGateLeaf(
  gate: GateNode,
  options: RunAcceptanceTreeLeavesOptions,
  validHoldout: boolean,
): Promise<ExecutedGateReceipt | null> {
  const identity = {gate_id: gate.id, candidate_ref: options.candidateRef};
  if (!validHoldout) {
    return {...identity, passed: false, counterexample_ref: `holdout_integrity_failed:${gate.id}`};
  }
  if (gate.check_argv === null) {
    if (gate.sealed_holdout_ref === null) return null;
    return gate.threshold === null ? {...identity, passed: true}
      : {...identity, passed: false, counterexample_ref: `missing_observed_value:${gate.id}`};
  }

  await requireLeafFiles(gate, options.workspaceRoot);
  const outcome = await runBoundedArgv({
    argv: gate.check_argv,
    cwd: options.workspaceRoot,
    timeoutSeconds: gate.timeout_seconds,
  });
  await requireLeafFiles(gate, options.workspaceRoot);

  if (outcome.timedOut) {
    return {
      gate_id: gate.id,
      passed: false,
      candidate_ref: options.candidateRef,
      counterexample_ref: `timeout_${gate.timeout_seconds}s:${gate.id}`,
    };
  }
  if (outcome.spawnError !== null) {
    return {
      gate_id: gate.id,
      passed: false,
      candidate_ref: options.candidateRef,
      counterexample_ref: `spawn_${outcome.spawnError}:${gate.id}`,
    };
  }
  if (outcome.exitCode !== 0) {
    return {
      gate_id: gate.id,
      passed: false,
      candidate_ref: options.candidateRef,
      counterexample_ref: `exit_${String(outcome.exitCode)}:${gate.id}`,
    };
  }

  if (gate.threshold !== null) {
    const observed = parseNumericStdoutValue(outcome.stdout);
    if (observed === null) {
      return {
        gate_id: gate.id,
        passed: false,
        candidate_ref: options.candidateRef,
        counterexample_ref: `missing_observed_value:${gate.id}`,
      };
    }
    return {
      gate_id: gate.id,
      passed: true,
      candidate_ref: options.candidateRef,
      observed_value: observed,
    };
  }

  return {
    gate_id: gate.id,
    passed: true,
    candidate_ref: options.candidateRef,
  };
}

async function measureMetricOnce(
  metric: MetricNode,
  cwd: string,
): Promise<number> {
  const argv = metric.measure_argv;
  if (!argv || argv.length === 0) {
    throw new Error(`MetricNode '${metric.id}' has no executable measure_argv`);
  }
  await requireLeafFiles(metric, cwd);
  const outcome = await runBoundedArgv({
    argv,
    cwd,
    timeoutSeconds: metric.timeout_seconds ?? 30,
  });
  await requireLeafFiles(metric, cwd);
  if (outcome.timedOut) {
    throw new Error(`MetricNode '${metric.id}' timed out after ${metric.timeout_seconds ?? 30}s`);
  }
  if (outcome.spawnError !== null) {
    throw new Error(`MetricNode '${metric.id}' failed to spawn (${outcome.spawnError})`);
  }
  if (outcome.exitCode !== 0) {
    throw new Error(`MetricNode '${metric.id}' exited with non-zero code ${String(outcome.exitCode)}`);
  }
  const value = parseNumericStdoutValue(outcome.stdout);
  if (value === null) {
    throw new Error(`MetricNode '${metric.id}' did not emit a finite numeric value on stdout`);
  }
  return value;
}

export function resolveDistinctBaselineWorkspaceRoot(
  workspaceRoot: string,
  baselineWorkspaceRoot?: string | null,
): string | null {
  if (
    baselineWorkspaceRoot === undefined ||
    baselineWorkspaceRoot === null ||
    baselineWorkspaceRoot.trim().length === 0
  ) {
    return null;
  }
  if (!existsSync(baselineWorkspaceRoot)) {
    throw new Error("Explicit baseline_workspace_root does not exist");
  }
  let st;
  try {
    st = statSync(baselineWorkspaceRoot);
  } catch {
    throw new Error("Explicit baseline_workspace_root is unreadable");
  }
  if (!st.isDirectory()) {
    throw new Error("Explicit baseline_workspace_root is not a directory");
  }
  const resolvedBaseline = realpathSync(baselineWorkspaceRoot);
  const resolvedCandidate = realpathSync(workspaceRoot);
  if (resolvedBaseline === resolvedCandidate) {
    throw new Error(
      "Explicit baseline_workspace_root must point to a distinct baseline workspace separate from candidate workspace_root",
    );
  }
  return resolvedBaseline;
}

// PATH launchers and host interpreters are host inputs. Only an immediate
// script operand is code here. Later arguments may refer to different data.
function programFiles(argv: readonly string[], paired: boolean): string[] {
  const [exe, script] = argv;
  if (!exe) throw new Error("Missing paired measurement program");
  const name = path.basename(exe);
  const python = isPythonInterpreterName(name);
  const node = name === "node" || name === "node.exe" || name === "nodejs";
  const direct = exe.includes(path.sep) || exe.includes("/");
  const files = direct && (!(python || node) || !path.isAbsolute(exe)) ? [exe] : [];
  if (python || node) {
    if (python ? script === "-c" : script === "-e" || script === "--eval") return files;
    if (!script || script.startsWith("-")) {
      if (!paired) return files;
      throw new Error("Paired measurement program requires an immediate script or inline command");
    }
    files.push(script);
  }
  return files;
}

async function programDigest(cwd: string, ref: string): Promise<string> {
  const file = path.resolve(cwd, ref);
  if (!statSync(file, {throwIfNoEntry: false})?.isFile()) {
    throw new Error("Measurement file must exist in both workspaces for paired runs and in the active workspace for single runs");
  }
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

async function metricSampler(metric: MetricNode, baseline: string | null, candidate: string) {
  const pins: {ref: string; digest: string}[] = [];
  for (const ref of programFiles(metric.measure_argv ?? [], baseline !== null)) {
    const reference = path.resolve(baseline ?? candidate, ref);
    if (baseline !== null && existsSync(reference)) {
      const relative = path.relative(realpathSync(candidate), realpathSync(reference));
      if (!relative.startsWith(".." + path.sep) && relative !== ".." && !path.isAbsolute(relative)) {
        throw new Error("Baseline measurement program must be outside the candidate workspace");
      }
    }
    const digest = await programDigest(baseline ?? candidate, ref);
    if (baseline !== null && await programDigest(candidate, ref) !== digest) {
      throw new Error("Paired measurement program differs between workspaces");
    }
    pins.push({ref, digest});
  }
  async function verify(cwd: string) {
    for (const {ref, digest} of pins) {
      if (await programDigest(cwd, ref) !== digest) {
        throw new Error("Measurement program changed during execution");
      }
    }
  }
  async function sample(cwd: string) {
    await verify(cwd);
    const value = await measureMetricOnce(metric, cwd);
    await verify(cwd);
    return value;
  }
  return {sample, identity: pins.length ? {measurement_program_digest: canonicalAuthoritySha256(pins)} : {}};
}

async function runSingleMetricLeaf(
  metric: MetricNode,
  options: RunAcceptanceTreeLeavesOptions,
  distinctBaselineCwd: string | null,
): Promise<ExecutedMetricReceipt | null> {
  if (!metric.measure_argv || metric.measure_argv.length === 0) {
    return null;
  }

  const {sample, identity} = await metricSampler(metric, distinctBaselineCwd, options.workspaceRoot);
  const receipt = {metric_id: metric.id, candidate_ref: options.candidateRef, ...identity};
  // Two-arm paired_abba requires a verified, distinct baseline workspace directory.
  if (distinctBaselineCwd !== null) {
    const abba = await runPairedAbbaLeaf({
      higherIsBetter: metric.higher_is_better,
      rounds: Math.max(1, Math.min(8, options.abbaRounds ?? 1)),
      measureBaseline: () => sample(distinctBaselineCwd),
      measureCandidate: () => sample(options.workspaceRoot),
    });
    return {
      ...receipt,
      value: abba.mean_b,
      relative_variance: abba.pooled_relative_variance,
      runner_strategy: "paired_abba",
    };
  }

  // Already escalated to paired_abba, or Turn-0 variance probe on single_shot metrics:
  if (metric.runner_strategy === "paired_abba" || metric.history.length === 0) {
    const probe = await probeMetricVariance(() =>
      sample(options.workspaceRoot),
    );
    // Only the evaluator decides whether this single-arm probe requires escalation.
    return {
      ...receipt,
      value: probe.mean,
      relative_variance: probe.relative_variance,
      runner_strategy: "single_shot",
    };
  }

  // Deterministic subsequent single_shot run
  const value = await sample(options.workspaceRoot);
  return {
    ...receipt,
    value,
    relative_variance: 0,
    runner_strategy: "single_shot",
  };
}

/**
 * Executes all eligible `GateNode`s (`check_argv` / `sealed_holdout_ref`) followed
 * by `MetricNode`s (`measure_argv`), returning structured evaluation receipts ready
 * for atomic CAS commit via `evaluateAcceptanceTree`.
 */
export async function runAcceptanceTreeLeaves(
  options: RunAcceptanceTreeLeavesOptions,
): Promise<RunAcceptanceTreeLeavesResult> {
  // A later leaf can change an earlier gate's inputs. Recheck before
  // returning any receipts, including gates reused by a filtered metric.
  const pinned = new Map(options.tree.gates.filter(g => g.validation_files !== undefined).map(g => [g.id, g]));
  const used = new Set<string>();
  for (const metric of options.tree.metrics) {
    if (!metric.measure_argv || (options.metricIds && !options.metricIds.includes(metric.id))) continue;
    for (const id of metric.prerequisite_gate_ids) {
      const gate = pinned.get(id);
      if (!gate || used.has(id)) continue;
      used.add(id);
      if (options.gateIds && !options.gateIds.includes(id)) {
        if (gate.snapshot_inputs?.length) {
          throw new AcceptanceTreeValidationError(`Include snapshot prerequisite '${id}' in this run`);
        }
        await requireLeafFiles(gate, options.workspaceRoot);
      }
    }
  }
  const receipts = await runSelectedLeaves(options);
  if (pinned.size || options.tree.metrics.some(m => m.validation_files)) {
    await requireRunFiles(options.tree, receipts, path.resolve(options.workspaceRoot),
      options.baselineWorkspaceRoot ? path.resolve(options.baselineWorkspaceRoot) : null);
  }
  return receipts;
}

// Derive the covered leaves from the actual observations, not the caller's
// execution summary. Filtered measurements can reuse a gate from a prior run.
export async function requireRunFiles(
  tree: AcceptanceTreeState, input: AcceptanceTreeEvaluationInput, candidate: unknown, baseline: unknown,
) {
  if (typeof candidate !== "string" || !path.isAbsolute(candidate)) {
    throw new AcceptanceTreeValidationError("Missing candidate workspace for baseline verification");
  }
  const results = input.gate_results ?? [];
  const byGate = new Map(results.map(r => [r.gate_id, r]));
  if (byGate.size !== results.length) throw new AcceptanceTreeValidationError("Duplicate gate in acceptance run");
  const gates = new Set(byGate.keys());
  const inputs = new Map<string, string>();
  const verify = batchVerifier(tree, candidate, inputs);
  const snapshots = [];
  const measured = new Map(tree.metrics.map(m => [m.id, m]));
  for (const sample of input.metric_readings ?? []) {
    const metric = measured.get(sample.metric_id);
    if (!metric) continue;
    for (const id of metric.prerequisite_gate_ids) gates.add(id);
    let paired = null;
    if (sample.runner_strategy === "paired_abba" && metric.validation_files) {
      if (typeof baseline !== "string" || !path.isAbsolute(baseline)) {
        throw new AcceptanceTreeValidationError("Missing paired baseline workspace");
      }
      paired = resolveDistinctBaselineWorkspaceRoot(candidate, baseline);
    }
    await verify(metric, paired, sample.snapshot_sha256);
    if (sample.snapshot_sha256) snapshots.push({metric_id: metric.id, sha256: sample.snapshot_sha256});
  }
  for (const gate of tree.gates) {
    if (!gates.has(gate.id)) continue;
    const observed = byGate.get(gate.id);
    await verify(gate, null, observed?.snapshot_sha256);
    if (observed?.snapshot_sha256) snapshots.push({gate_id: gate.id, sha256: observed.snapshot_sha256});
  }
  return {snapshots, inputs: Object.fromEntries(inputs)};
}

async function runSelectedLeaves(options: RunAcceptanceTreeLeavesOptions): Promise<RunAcceptanceTreeLeavesResult> {
  const distinctBaselineCwd = resolveDistinctBaselineWorkspaceRoot(
    options.workspaceRoot,
    options.baselineWorkspaceRoot,
  );
  const gateFilter = options.gateIds ? new Set(options.gateIds) : null;
  const metricFilter = options.metricIds ? new Set(options.metricIds) : null;

  const seals = holdoutChecks(options);
  const sealedGates = new Map(options.tree.gates.filter(g => g.sealed_holdout_ref !== null).map(g => [g.id, g]));
  const gateResults: ExecutedGateReceipt[] = [];
  const executedGateIds: string[] = [];
  const skippedGateIds: string[] = [];

  for (const gate of options.tree.gates) {
    if (gateFilter && !gateFilter.has(gate.id)) {
      skippedGateIds.push(gate.id);
      continue;
    }
    const validHoldout = seals.verify(gate);
    const receipt = await withLeafSnapshot(options.tree, gate, options.workspaceRoot, null,
      workspaceRoot => runSingleGateLeaf(gate, {...options, workspaceRoot}, validHoldout));
    if (receipt === null) {
      skippedGateIds.push(gate.id);
    } else {
      gateResults.push(receipt);
      executedGateIds.push(gate.id);
    }
  }

  const metricReadings: ExecutedMetricReceipt[] = [];
  const executedMetricIds: string[] = [];
  const skippedMetricIds: string[] = [];

  const blocked = metricFilter ? null : repeatedBlockedMetrics(options.tree, options.candidateRef, gateResults);
  for (const metric of options.tree.metrics) {
    if (metricFilter ? !metricFilter.has(metric.id) : blocked?.has(metric.id)) {
      skippedMetricIds.push(metric.id);
      continue;
    }
    // Filters may reuse a prior verdict, but the sample must still match now.
    if (metric.measure_argv?.length) {
      const invalid = metric.prerequisite_gate_ids.find(id => {
        const gate = sealedGates.get(id);
        return gate !== undefined && !seals.verify(gate);
      });
      if (invalid !== undefined) {
        if (gateFilter && !gateFilter.has(invalid)) throw new Error(`Invalid sealed holdout for ${invalid}`);
        skippedMetricIds.push(metric.id);
        continue;
      }
      if (!seals.verify(metric)) throw new Error(`Invalid sealed holdout for ${metric.id}`);
    }
    const receipt = await withLeafSnapshot(options.tree, metric, options.workspaceRoot, distinctBaselineCwd,
      (workspaceRoot, baseline) => runSingleMetricLeaf(metric, {...options, workspaceRoot}, baseline));
    if (receipt === null) {
      skippedMetricIds.push(metric.id);
    } else {
      metricReadings.push(receipt);
      executedMetricIds.push(metric.id);
    }
  }

  seals.finish();
  return {
    candidate_ref: options.candidateRef,
    gate_results: gateResults,
    metric_readings: metricReadings,
    executed_gate_ids: executedGateIds,
    executed_metric_ids: executedMetricIds,
    skipped_gate_ids: skippedGateIds,
    skipped_metric_ids: skippedMetricIds,
  };
}

async function runCliFromStdin(): Promise<void> {
  const raw = readFileSync(0, "utf8");
  const payload = JSON.parse(raw) as {
    tree: AcceptanceTreeState;
    workspace_root: string;
    baseline_workspace_root?: string | null;
    candidate_ref: string;
    gate_ids?: string[];
    metric_ids?: string[];
    sealed_holdout_manifests?: Record<string, OutOfTreeSealedHoldoutManifest>;
    abba_rounds?: number;
  };
  const res = await runAcceptanceTreeLeaves({
    tree: payload.tree,
    workspaceRoot: path.resolve(payload.workspace_root),
    baselineWorkspaceRoot: payload.baseline_workspace_root
      ? path.resolve(payload.baseline_workspace_root)
      : null,
    candidateRef: payload.candidate_ref,
    gateIds: payload.gate_ids,
    metricIds: payload.metric_ids,
    sealedHoldoutManifests: payload.sealed_holdout_manifests,
    abbaRounds: payload.abba_rounds,
  });
  process.stdout.write(`${JSON.stringify({ ok: true, ...res })}\n`);
}

if (
  process.argv[1] &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))
) {
  runCliFromStdin().catch((err: unknown) => {
    process.stdout.write(
      `${JSON.stringify({
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      })}\n`,
    );
    process.exitCode = 1;
  });
}
