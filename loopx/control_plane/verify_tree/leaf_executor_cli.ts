/**
 * Domain-neutral CLI entrypoint for Stage-1C Auto-Escalated VerifyTree leaf executors:
 *   - `seal`: freeze Turn-0 read-only holdout files strictly outside the solver workspace
 *   - `verify-seal`: verify holdout immutability, SHA-256 digests, and directory inventory
 *   - `run-paired-abba`: execute arbitrary domain-neutral subprocess metric evaluators with
 *     Turn-0 variance probing, automatic single_shot -> paired_abba escalation, linear-drift
 *     cancellation, and optional pre/post out_of_tree_seal enforcement.
 *
 * Reads JSON configuration from stdin (or `--input <path>`), prints structured JSON to stdout.
 * Exit codes: 0 = ok, 1 = failed/regressed/inconclusive, 2 = invalid CLI arguments or JSON input.
 */

import { readFileSync } from "node:fs";
import {
  type FreezeOutOfTreeSealOptions,
  type OutOfTreeSealManifest,
  freezeOutOfTreeSeal,
  verifyOutOfTreeSeal,
} from "./out_of_tree_seal.ts";
import { readRegularTextSync } from "./verify_tree_regular_file_io.ts";

const MAX_LEAF_CLI_INPUT_BYTES = 16 * 1024 * 1024;
import {
  type CommandMeasurementSpec,
  type LeafExecutionStrategy,
  type SampleTimestampAnchor,
  createCommandMetricSampler,
  resolveMeasurementOptions,
  runAdaptivePairedLeaf,
  validateMetricExtractorSpec,
} from "./paired_abba.ts";

class InvalidCliInputError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function writeError(code: string, message: string, exitCode: number): void {
  process.stdout.write(`${JSON.stringify({ ok: false, error_code: code, error: message })}\n`);
  process.exitCode = exitCode;
}

function readJsonInput(args: readonly string[]): unknown {
  const inputIdx = args.indexOf("--input");
  const raw =
    inputIdx >= 0 && args[inputIdx + 1]
      ? readRegularTextSync(args[inputIdx + 1], { maxBytes: MAX_LEAF_CLI_INPUT_BYTES })
      : readFileSync(0, "utf8");
  return JSON.parse(raw);
}

function parseCommandSpec(raw: unknown, field: string): CommandMeasurementSpec {
  if (
    !isRecord(raw) ||
    !Array.isArray(raw.argv) ||
    raw.argv.length === 0 ||
    raw.argv.some((item) => typeof item !== "string") ||
    !raw.argv[0]?.trim()
  ) {
    throw new InvalidCliInputError(
      "invalid_paired_abba_input",
      `Invalid ${field}: expected object with non-empty string[] argv`,
    );
  }
  if (raw.cwd !== undefined && typeof raw.cwd !== "string") {
    throw new InvalidCliInputError(
      "invalid_paired_abba_input",
      `Invalid ${field}.cwd: expected string`,
    );
  }
  if (raw.env !== undefined && !isRecord(raw.env)) {
    throw new InvalidCliInputError(
      "invalid_paired_abba_input",
      `Invalid ${field}.env: expected object`,
    );
  }
  if (
    raw.timeoutMs !== undefined &&
    (typeof raw.timeoutMs !== "number" || !Number.isFinite(raw.timeoutMs) || raw.timeoutMs <= 0)
  ) {
    throw new InvalidCliInputError(
      "invalid_paired_abba_input",
      `Invalid ${field}.timeoutMs: expected a positive finite number`,
    );
  }
  let metricExtractor: CommandMeasurementSpec["metricExtractor"];
  if (raw.metricExtractor !== undefined) {
    try {
      metricExtractor = validateMetricExtractorSpec(
        raw.metricExtractor,
        `${field}.metricExtractor`,
      );
    } catch (err) {
      throw new InvalidCliInputError(
        "invalid_paired_abba_input",
        err instanceof Error ? err.message : String(err),
      );
    }
  }
  const spec: CommandMeasurementSpec = {
    argv: raw.argv as string[],
    ...(typeof raw.cwd === "string" ? { cwd: raw.cwd } : {}),
    ...(isRecord(raw.env)
      ? { env: Object.fromEntries(Object.entries(raw.env).map(([k, v]) => [k, String(v)])) }
      : {}),
    ...(typeof raw.timeoutMs === "number" ? { timeoutMs: raw.timeoutMs } : {}),
    ...(metricExtractor !== undefined ? { metricExtractor } : {}),
  };
  return spec;
}

function parseSeal(value: unknown, field: "sealedHoldout" | "verify-seal") {
  const code = field === "sealedHoldout" ? "invalid_paired_abba_input" : "invalid_verify_seal_input";
  if (!isRecord(value) || (value.ok !== undefined && value.ok !== true) || !isRecord(value.manifest)) {
    throw new InvalidCliInputError(code, `Expected a successful ${field} binding with a manifest object`);
  }
  const { solverWritableRoot } = value;
  if (solverWritableRoot !== undefined && (typeof solverWritableRoot !== "string" || !solverWritableRoot.trim())) {
    throw new InvalidCliInputError(code, `Invalid ${field}.solverWritableRoot: expected a nonempty path`);
  }
  return {
    manifest: value.manifest as unknown as OutOfTreeSealManifest,
    ...(solverWritableRoot === undefined ? {} : { solverWritableRoot }),
  };
}

async function main(): Promise<void> {
  const [subcommand, ...rest] = process.argv.slice(2);
  if (!subcommand || !["seal", "verify-seal", "run-paired-abba"].includes(subcommand)) {
    writeError(
      "invalid_subcommand",
      "Expected subcommand: seal | verify-seal | run-paired-abba",
      2,
    );
    return;
  }

  let input: unknown;
  try {
    input = readJsonInput(rest);
  } catch (err) {
    writeError("invalid_json_input", err instanceof Error ? err.message : "Failed to parse JSON input", 2);
    return;
  }
  if (!isRecord(input)) {
    writeError("invalid_json_input", "Expected a JSON object input", 2);
    return;
  }

  try {
    if (subcommand === "seal") {
      const options: FreezeOutOfTreeSealOptions = {
        sealId: String(input.sealId ?? ""),
        sourceRoot: String(input.sourceRoot ?? ""),
        relativePaths: Array.isArray(input.relativePaths) ? input.relativePaths.map(String) : [],
        sealDestinationRoot: String(input.sealDestinationRoot ?? ""),
        solverWritableRoot: String(input.solverWritableRoot ?? ""),
        ...(input.linkMode !== undefined
          ? { linkMode: input.linkMode as FreezeOutOfTreeSealOptions["linkMode"] }
          : {}),
      };
      const manifest = freezeOutOfTreeSeal(options);
      process.stdout.write(`${JSON.stringify({ ok: true, manifest })}\n`);
      process.exitCode = 0;
      return;
    }

    if (subcommand === "verify-seal") {
      const binding = parseSeal(input, "verify-seal");
      const result = verifyOutOfTreeSeal(binding.manifest, binding);
      process.stdout.write(`${JSON.stringify(result)}\n`);
      process.exitCode = result.ok ? 0 : 1;
      return;
    }

    // subcommand === "run-paired-abba"
    if (typeof input.higherIsBetter !== "boolean") {
      writeError("invalid_paired_abba_input", "Expected boolean 'higherIsBetter'", 2);
      return;
    }
    if (input.baselineCommand === undefined || input.baselineCommand === null) {
      writeError(
        "invalid_paired_abba_input",
        "Comparative run-paired-abba requires 'baselineCommand'",
        2,
      );
      return;
    }
    if (
      input.sampleTimestampAnchor !== undefined &&
      input.sampleTimestampAnchor !== "completion" &&
      input.sampleTimestampAnchor !== "midpoint" &&
      input.sampleTimestampAnchor !== "start"
    ) {
      writeError(
        "invalid_paired_abba_input",
        "Expected 'sampleTimestampAnchor' to be 'completion', 'midpoint', or 'start'",
        2,
      );
      return;
    }
    let measurement;
    try {
      measurement = resolveMeasurementOptions(input);
    } catch (err) {
      throw new InvalidCliInputError(
        "invalid_paired_abba_input",
        err instanceof Error ? err.message : String(err),
      );
    }
    const candidateSpec = parseCommandSpec(input.candidateCommand, "candidateCommand");
    const baselineSpec = parseCommandSpec(input.baselineCommand, "baselineCommand");

    const sealedHoldout = input.sealedHoldout === undefined ? undefined : parseSeal(input.sealedHoldout, "sealedHoldout");

    const receipt = await runAdaptivePairedLeaf({
      strategy: input.strategy as LeafExecutionStrategy | undefined,
      higherIsBetter: input.higherIsBetter,
      measureCandidate: createCommandMetricSampler(candidateSpec),
      measureBaseline: createCommandMetricSampler(baselineSpec),
      ...measurement,
      ...(input.sampleTimestampAnchor !== undefined
        ? { sampleTimestampAnchor: input.sampleTimestampAnchor as SampleTimestampAnchor }
        : {}),
      ...(sealedHoldout ? { sealedHoldout } : {}),
    });
    process.stdout.write(`${JSON.stringify(receipt)}\n`);
    process.exitCode = receipt.ok ? 0 : 1;
  } catch (err) {
    if (err instanceof InvalidCliInputError) {
      writeError(err.code, err.message, 2);
      return;
    }
    writeError("leaf_executor_error", err instanceof Error ? err.message : String(err), 1);
  }
}

void main();
