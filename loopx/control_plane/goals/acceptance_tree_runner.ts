/**
 * Domain-neutral lock-free executable runner for Goal `AcceptanceTree` nodes:
 *
 * 1. `GateNode` execution (`check_argv` + optional `OutOfTreeSealedHoldoutManifest` verification):
 *    - Spawns `check_argv` directly without shell interpolation (`shell: false`),
 *      bounded by `gate.timeout_seconds` inside `workspace_root`.
 *    - When `gate.threshold !== null`, parses structured JSON (`{"observed_value": N}` /
 *      `{"value": N}`) or the trailing finite numeric token from stdout; missing numeric
 *      output fails closed (`missing_observed_value:<gate_id>`).
 *    - Verifies out-of-tree sealed holdout manifests when supplied so any tampered or
 *      writable holdout deterministically fails the gate before metric evaluation.
 *
 * 2. `MetricNode` execution (`measure_argv` + Turn-0 Dual-Probe Auto-`paired_abba` Escalation):
 *    - Spawns `measure_argv` (`shell: false`, bounded by `metric.timeout_seconds`).
 *    - With a distinct baseline, compare entrypoint bytes around each ABBA
 *      sample. Without one, high variance requests a future paired run.
 */

import { spawn } from "node:child_process";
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
  PAIRED_ABBA_VARIANCE_THRESHOLD,
  repeatedBlockedMetrics,
  type AcceptanceTreeState,
  type GateNode,
  type MetricNode,
  type MetricRunnerStrategy,
} from "./acceptance_tree.ts";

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
  readonly gate_id: string;
  readonly passed: boolean;
  readonly candidate_ref: string;
  readonly observed_value?: number | null;
  readonly counterexample_ref?: string | null;
}

export interface ExecutedMetricReceipt {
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

async function runSingleGateLeaf(
  gate: GateNode,
  options: RunAcceptanceTreeLeavesOptions,
): Promise<ExecutedGateReceipt | null> {
  // 1. Verify out-of-tree sealed holdout integrity when manifest is supplied
  if (gate.sealed_holdout_ref !== null && options.sealedHoldoutManifests) {
    const manifest =
      options.sealedHoldoutManifests[gate.id] ??
      options.sealedHoldoutManifests[gate.sealed_holdout_ref];
    if (manifest) {
      const check = verifyOutOfTreeSealedHoldout(manifest, options.workspaceRoot);
      if (!check.ok || check.seal_digest !== gate.sealed_holdout_ref) {
        return {
          gate_id: gate.id,
          passed: false,
          candidate_ref: options.candidateRef,
          counterexample_ref: `holdout_integrity_failed:${gate.id}`,
        };
      }
      if (gate.check_argv === null) {
        return {
          gate_id: gate.id,
          passed: true,
          candidate_ref: options.candidateRef,
        };
      }
    }
  }

  if (gate.check_argv === null) {
    return null;
  }

  const outcome = await runBoundedArgv({
    argv: gate.check_argv,
    cwd: options.workspaceRoot,
    timeoutSeconds: gate.timeout_seconds,
  });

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
  const outcome = await runBoundedArgv({
    argv,
    cwd,
    timeoutSeconds: metric.timeout_seconds ?? 30,
  });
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
function pairedProgramFiles(argv: readonly string[]): string[] {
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
      throw new Error("Paired measurement program requires an immediate script or inline command");
    }
    files.push(script);
  }
  return files;
}

async function programDigest(cwd: string, ref: string): Promise<string> {
  const file = path.resolve(cwd, ref);
  if (!statSync(file, {throwIfNoEntry: false})?.isFile()) {
    throw new Error("Paired measurement program must exist in both workspaces");
  }
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  return hash.digest("hex");
}

async function pairedSampler(metric: MetricNode, baseline: string, candidate: string) {
  const pins: {ref: string; digest: string}[] = [];
  for (const ref of pairedProgramFiles(metric.measure_argv ?? [])) {
    const reference = path.resolve(baseline, ref);
    if (existsSync(reference)) {
      const relative = path.relative(realpathSync(candidate), realpathSync(reference));
      if (!relative.startsWith(".." + path.sep) && relative !== ".." && !path.isAbsolute(relative)) {
        throw new Error("Baseline measurement program must be outside the candidate workspace");
      }
    }
    const digest = await programDigest(baseline, ref);
    if (await programDigest(candidate, ref) !== digest) {
      throw new Error("Paired measurement program differs between workspaces");
    }
    pins.push({ref, digest});
  }
  async function verify(cwd: string) {
    for (const {ref, digest} of pins) {
      if (await programDigest(cwd, ref) !== digest) {
        throw new Error("Paired measurement program changed during execution");
      }
    }
  }
  return async (cwd: string) => {
    await verify(cwd);
    const value = await measureMetricOnce(metric, cwd);
    await verify(cwd);
    return value;
  };
}

async function runSingleMetricLeaf(
  metric: MetricNode,
  options: RunAcceptanceTreeLeavesOptions,
  distinctBaselineCwd: string | null,
): Promise<ExecutedMetricReceipt | null> {
  if (!metric.measure_argv || metric.measure_argv.length === 0) {
    return null;
  }

  // Two-arm paired_abba requires a verified, distinct baseline workspace directory.
  if (distinctBaselineCwd !== null) {
    const sample = await pairedSampler(metric, distinctBaselineCwd, options.workspaceRoot);
    const abba = await runPairedAbbaLeaf({
      higherIsBetter: metric.higher_is_better,
      rounds: Math.max(1, Math.min(8, options.abbaRounds ?? 1)),
      measureBaseline: () => sample(distinctBaselineCwd),
      measureCandidate: () => sample(options.workspaceRoot),
    });
    return {
      metric_id: metric.id,
      candidate_ref: options.candidateRef,
      value: abba.mean_b,
      relative_variance: abba.pooled_relative_variance,
      runner_strategy: "paired_abba",
    };
  }

  // Already escalated to paired_abba, or Turn-0 variance probe on single_shot metrics:
  if (metric.runner_strategy === "paired_abba" || metric.history.length === 0) {
    const probe = await probeMetricVariance(() =>
      measureMetricOnce(metric, options.workspaceRoot),
    );
    if (probe.relative_variance <= PAIRED_ABBA_VARIANCE_THRESHOLD && metric.runner_strategy !== "paired_abba") {
      return {
        metric_id: metric.id,
        candidate_ref: options.candidateRef,
        value: probe.mean,
        relative_variance: probe.relative_variance,
        runner_strategy: "single_shot",
      };
    }
    // High-jitter (>1%) or paired_abba metric without a distinct baseline workspace:
    // record truthful single_shot candidate evidence so evaluateAcceptanceTree escalates to
    // paired_abba and holds this reading as diagnostic_only until a distinct baseline is supplied.
    return {
      metric_id: metric.id,
      candidate_ref: options.candidateRef,
      value: probe.mean,
      relative_variance: probe.relative_variance,
      runner_strategy: "single_shot",
    };
  }

  // Deterministic subsequent single_shot run
  const value = await measureMetricOnce(metric, options.workspaceRoot);
  return {
    metric_id: metric.id,
    candidate_ref: options.candidateRef,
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
  const distinctBaselineCwd = resolveDistinctBaselineWorkspaceRoot(
    options.workspaceRoot,
    options.baselineWorkspaceRoot,
  );
  const gateFilter = options.gateIds ? new Set(options.gateIds) : null;
  const metricFilter = options.metricIds ? new Set(options.metricIds) : null;

  const gateResults: ExecutedGateReceipt[] = [];
  const executedGateIds: string[] = [];
  const skippedGateIds: string[] = [];

  for (const gate of options.tree.gates) {
    if (gateFilter && !gateFilter.has(gate.id)) {
      skippedGateIds.push(gate.id);
      continue;
    }
    const receipt = await runSingleGateLeaf(gate, options);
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
    const receipt = await runSingleMetricLeaf(metric, options, distinctBaselineCwd);
    if (receipt === null) {
      skippedMetricIds.push(metric.id);
    } else {
      metricReadings.push(receipt);
      executedMetricIds.push(metric.id);
    }
  }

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
