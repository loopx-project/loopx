/** Single TypeScript owner for unified LoopX Turn execution capabilities:
 * opt-in high-watermark semantic-unit folding (`fold_mode: off | high_watermark`)
 * and opt-in 5-stage H2 research mode (`checkpoint_ratchet` + clean-session fork
 * + bounded `dead_end_ledger` injection).
 *
 * Pure, deterministic, browser-safe, strictly default-off: zero node:* imports
 * and zero direct filesystem/store I/O so CLI, Workbench, and Benchmark hosts
 * all consume one typed effective configuration contract. */
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {normalizeExploreMetricProfile} from "../capabilities/explore_measurements.ts";
import {jsonObject, optionalNonEmptyString} from "../runtime_decode.ts";
import {normalizeStageThenSwapConfig} from "../quota/stage_then_swap.ts";
import {isLongHorizonWorkload} from "./semantic_unit_fold_core.ts";
import {decodeSemanticUnitFoldOption} from "./semantic_unit_fold_settlement.ts";

export const TURN_EXECUTION_CONFIG_SCHEMA = "loopx_turn_execution_config_v0";
export const EFFECTIVE_LAUNCH_CONFIG_SCHEMA = "loopx_effective_launch_config_v0";

const SHA256_HEX_RE = /^[a-f0-9]{64}$/;
const FOLD_CAPABILITY_FLAGS = new Set(["fold_and_prefetch", "in_tree_span_fold"]);

const SUPPORTED_FOLD_MODES = new Set(["off", "high_watermark"]);
const SUPPORTED_SETTLE_TRIGGERS = new Set([
  "validated_completion",
  "validated_progress_or_completion",
]);
const DEFAULT_RESEARCH_NODE_ID = "node:checkpoint_ratchet";
const DEFAULT_EVAL_TIMEOUT_SECONDS = 60;
const MAX_EVAL_TIMEOUT_SECONDS = 600;
const MAX_CALIBRATION_REPEATS = 64;
const MAX_RESEARCH_CONTEXT_MARKDOWN_CHARS = 3200;

function optionalBoundedNumber(
  value: unknown,
  label: string,
  min: number,
  max: number,
  {exclusiveMin = false}: {exclusiveMin?: boolean} = {},
): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a finite number`);
  }
  if ((exclusiveMin ? value <= min : value < min) || value > max) {
    throw new EffectRuntimeRequestError(
      `${label} must be ${exclusiveMin ? "greater than" : "at least"} ${min} and at most ${max}`,
    );
  }
  return value;
}

function optionalBoundedInt(value: unknown, label: string, min: number, max: number): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new EffectRuntimeRequestError(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function optionalBool(value: unknown, label: string): boolean | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} must be a boolean`);
  }
  return value;
}

function optionalSingleLineString(value: unknown, label: string, maxLen = 256): string | null {
  const text = optionalNonEmptyString(value, label);
  if (text === null) return null;
  if (text.includes("\n") || text.includes("\r")) {
    throw new EffectRuntimeRequestError(`${label} must be a single-line string`);
  }
  if (text.length > maxLen) {
    throw new EffectRuntimeRequestError(`${label} must be at most ${maxLen} characters`);
  }
  return text;
}

function normalizeEvalCmd(value: unknown): string[] | null {
  if (value === undefined || value === null) return null;
  if (!Array.isArray(value) || value.length === 0) {
    throw new EffectRuntimeRequestError("research_mode.eval_cmd must be a non-empty argv array of strings");
  }
  const argv: string[] = [];
  for (let i = 0; i < value.length; i += 1) {
    const item = value[i];
    if (typeof item !== "string" || item.length === 0) {
      throw new EffectRuntimeRequestError(`research_mode.eval_cmd[${i}] must be a non-empty string`);
    }
    argv.push(item);
  }
  return argv;
}

function normalizeCalibrationRepeats(value: unknown): number[] | null {
  if (value === undefined || value === null) return null;
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError("research_mode.calibration_repeats must be an array of finite numbers");
  }
  if (value.length > MAX_CALIBRATION_REPEATS) {
    throw new EffectRuntimeRequestError(
      `research_mode.calibration_repeats may contain at most ${MAX_CALIBRATION_REPEATS} entries`,
    );
  }
  const out: number[] = [];
  for (let i = 0; i < value.length; i += 1) {
    const item = value[i];
    if (typeof item !== "number" || !Number.isFinite(item)) {
      throw new EffectRuntimeRequestError(`research_mode.calibration_repeats[${i}] must be a finite number`);
    }
    out.push(item);
  }
  return out;
}

function resolveFoldModeValue(value: unknown, label: string): "off" | "high_watermark" | null {
  if (value === undefined || value === null || value === "") return null;
  if (typeof value !== "string" || !SUPPORTED_FOLD_MODES.has(value)) {
    throw new EffectRuntimeRequestError(`${label} must be one of off, high_watermark`);
  }
  return value as "off" | "high_watermark";
}

function resolveSettleTrigger(value: unknown): "validated_completion" | "validated_progress_or_completion" {
  if (value === undefined || value === null || value === "") {
    return "validated_completion";
  }
  if (typeof value !== "string" || !SUPPORTED_SETTLE_TRIGGERS.has(value)) {
    throw new EffectRuntimeRequestError(
      "research_mode.settle_trigger must be one of validated_completion, validated_progress_or_completion",
    );
  }
  return value as "validated_completion" | "validated_progress_or_completion";
}

function resolveEffectiveFold(params: JsonObject, longGoal: boolean): {
  enabled: boolean;
  mode: "off" | "high_watermark";
  source: "cli" | "goal_policy" | "default";
  high_watermark_ratio: number | null;
  high_watermark_tokens: number | null;
  semantic_unit_fold: JsonObject | null;
} {
  const cliFoldMode = resolveFoldModeValue(params.cli_fold_mode, "fold_mode");
  const cliFoldJson = jsonObject(params.cli_semantic_unit_fold);
  if (params.cli_semantic_unit_fold !== undefined && params.cli_semantic_unit_fold !== null && !cliFoldJson) {
    throw new EffectRuntimeRequestError("semantic_unit_fold must be a JSON object");
  }
  const cliJsonMode = cliFoldJson ? resolveFoldModeValue(cliFoldJson.mode, "semantic_unit_fold.mode") : null;
  const cliJsonEnabled = cliFoldJson ? optionalBool(cliFoldJson.enabled, "semantic_unit_fold.enabled") : null;

  const goalPolicy = jsonObject(params.goal_policy) ?? {};
  const turnExecPolicy = jsonObject(goalPolicy.turn_execution) ?? {};
  const goalFoldMode = resolveFoldModeValue(
    turnExecPolicy.fold_mode ?? goalPolicy.fold_mode,
    "goal_policy.turn_execution.fold_mode",
  );
  const goalFoldJson =
    jsonObject(turnExecPolicy.semantic_unit_fold) ?? jsonObject(goalPolicy.semantic_unit_fold);
  const goalJsonMode = goalFoldJson ? resolveFoldModeValue(goalFoldJson.mode, "goal_policy.semantic_unit_fold.mode") : null;
  const goalJsonEnabled = goalFoldJson
    ? optionalBool(goalFoldJson.enabled, "goal_policy.semantic_unit_fold.enabled")
    : null;

  const cliExplicitOff =
    cliFoldMode === "off" || cliJsonMode === "off" || cliJsonEnabled === false;
  if (cliExplicitOff) {
    return {
      enabled: false,
      mode: "off",
      source: "cli",
      high_watermark_ratio: null,
      high_watermark_tokens: null,
      semantic_unit_fold: null,
    };
  }

  const cliExplicitOn =
    cliFoldMode === "high_watermark" || cliJsonMode === "high_watermark" || cliJsonEnabled === true;

  const goalExplicitOff =
    goalFoldMode === "off" || goalJsonMode === "off" || goalJsonEnabled === false;
  const goalExplicitOn =
    !goalExplicitOff &&
    (goalFoldMode === "high_watermark" || goalJsonMode === "high_watermark" || goalJsonEnabled === true);

  if (!cliExplicitOn && !goalExplicitOn) {
    return {
      enabled: false,
      mode: "off",
      source: goalExplicitOff ? "goal_policy" : "default",
      high_watermark_ratio: null,
      high_watermark_tokens: null,
      semantic_unit_fold: null,
    };
  }

  const source: "cli" | "goal_policy" = cliExplicitOn ? "cli" : "goal_policy";
  const mergedRaw: JsonObject = {
    ...(goalFoldJson ?? {}),
    ...(cliFoldJson ?? {}),
    enabled: true,
    mode: "high_watermark",
  };
  // A CLI override may tighten the budget but cannot relabel a long Goal.
  if (longGoal || [goalFoldJson, cliFoldJson].some(fold => isLongHorizonWorkload(fold?.workload_class))) {
    mergedRaw.workload_class = "long_horizon";
  }
  const highWatermarkRatio = optionalBoundedNumber(
    mergedRaw.high_watermark_ratio,
    "semantic_unit_fold.high_watermark_ratio",
    0,
    1,
    {exclusiveMin: true},
  );
  const highWatermarkTokens = optionalBoundedInt(
    mergedRaw.high_watermark_tokens,
    "semantic_unit_fold.high_watermark_tokens",
    1,
    10_000_000,
  );
  const decoded = decodeSemanticUnitFoldOption({semantic_unit_fold: mergedRaw});
  if (decoded.active !== true || !jsonObject(decoded.config)) {
    throw new EffectRuntimeRequestError("semantic_unit_fold configuration could not be activated");
  }
  const normalizedFold: JsonObject = {
    ...mergedRaw,
    ...(jsonObject(decoded.config) ?? {}),
    enabled: true,
    mode: "high_watermark",
    ...(highWatermarkRatio !== null ? {high_watermark_ratio: highWatermarkRatio} : {}),
    ...(highWatermarkTokens !== null ? {high_watermark_tokens: highWatermarkTokens} : {}),
  };
  return {
    enabled: true,
    mode: "high_watermark",
    source,
    high_watermark_ratio: highWatermarkRatio,
    high_watermark_tokens: highWatermarkTokens,
    semantic_unit_fold: normalizedFold,
  };
}

function resolveEffectiveResearchMode(params: JsonObject): {
  enabled: boolean;
  source: "cli" | "goal_policy" | "default";
  config: JsonObject | null;
  projection: JsonObject;
} {
  const cliFlag = optionalBool(params.cli_research_mode, "research_mode");
  const cliJson = jsonObject(params.cli_research_mode_json);
  if (params.cli_research_mode_json !== undefined && params.cli_research_mode_json !== null && !cliJson) {
    throw new EffectRuntimeRequestError("research_mode_json must be a JSON object");
  }
  const cliJsonEnabled = cliJson ? optionalBool(cliJson.enabled, "research_mode.enabled") : null;

  const goalPolicy = jsonObject(params.goal_policy) ?? {};
  const turnExecPolicy = jsonObject(goalPolicy.turn_execution) ?? {};
  const rawGoalResearch = turnExecPolicy.research_mode ?? goalPolicy.research_mode;
  const goalJson = jsonObject(rawGoalResearch);
  const goalBool = typeof rawGoalResearch === "boolean" ? rawGoalResearch : null;
  if (rawGoalResearch !== undefined && rawGoalResearch !== null && !goalJson && goalBool === null) {
    throw new EffectRuntimeRequestError("goal_policy.turn_execution.research_mode must be a boolean or object");
  }
  const goalJsonEnabled = goalJson ? optionalBool(goalJson.enabled, "goal_policy.research_mode.enabled") : null;

  const disabledProjection = (source: "cli" | "goal_policy" | "default"): JsonObject => ({
    enabled: false,
    source,
    node_id: null,
    settle_trigger: null,
    has_profiles_path: false,
    has_inline_authoritative: false,
    has_eval_cmd: false,
    eval_cmd_argc: 0,
    eval_timeout_seconds: null,
    fork_on_verification_failure: null,
    fork_on_incumbent_regression: null,
  });

  if (cliFlag === false || cliJsonEnabled === false) {
    return {enabled: false, source: "cli", config: null, projection: disabledProjection("cli")};
  }

  const cliHasObjectConfig = cliJson !== null && Object.keys(cliJson).length > 0;
  const cliExplicitOn = cliFlag === true || cliJsonEnabled === true || cliHasObjectConfig;
  const goalExplicitOff = goalBool === false || goalJsonEnabled === false;
  const goalExplicitOn = !goalExplicitOff && (goalBool === true || goalJsonEnabled === true);

  if (!cliExplicitOn && !goalExplicitOn) {
    const src = goalExplicitOff ? "goal_policy" : "default";
    return {enabled: false, source: src, config: null, projection: disabledProjection(src)};
  }

  const source: "cli" | "goal_policy" = cliExplicitOn ? "cli" : "goal_policy";
  const merged: JsonObject = {
    ...(goalJson ?? {}),
    ...(cliJson ?? {}),
    enabled: true,
  };

  const nodeId = optionalSingleLineString(merged.node_id, "research_mode.node_id", 128) ?? DEFAULT_RESEARCH_NODE_ID;
  const profilesPath = optionalSingleLineString(merged.profiles_path, "research_mode.profiles_path", 1024);
  const rawAuth = merged.authoritative;
  const authoritative =
    rawAuth !== undefined && rawAuth !== null
      ? normalizeExploreMetricProfile(rawAuth, "research_mode.authoritative")
      : null;
  const rawProxy = merged.proxy;
  const proxy =
    rawProxy !== undefined && rawProxy !== null
      ? normalizeExploreMetricProfile(rawProxy, "research_mode.proxy")
      : null;

  if (!profilesPath && !authoritative) {
    throw new EffectRuntimeRequestError(
      "research_mode requires either profiles_path or an inline authoritative metric profile",
    );
  }

  const evalCmd = normalizeEvalCmd(merged.eval_cmd);
  const evalTimeoutSeconds =
    optionalBoundedNumber(
      merged.eval_timeout_seconds,
      "research_mode.eval_timeout_seconds",
      1,
      MAX_EVAL_TIMEOUT_SECONDS,
    ) ?? DEFAULT_EVAL_TIMEOUT_SECONDS;
  const minStallSteps = optionalBoundedInt(merged.min_stall_steps, "research_mode.min_stall_steps", 2, 16);
  const theoreticalBound =
    merged.theoretical_bound === undefined || merged.theoretical_bound === null
      ? null
      : optionalBoundedNumber(merged.theoretical_bound, "research_mode.theoretical_bound", -1e15, 1e15);
  const calibrationRepeats = normalizeCalibrationRepeats(merged.calibration_repeats);
  const forkOnVerificationFailure =
    optionalBool(merged.fork_on_verification_failure, "research_mode.fork_on_verification_failure") ?? true;
  const forkOnIncumbentRegression =
    optionalBool(merged.fork_on_incumbent_regression, "research_mode.fork_on_incumbent_regression") ?? false;
  const settleTrigger = resolveSettleTrigger(merged.settle_trigger);

  const normalizedConfig: JsonObject = {
    enabled: true,
    source,
    node_id: nodeId,
    profiles_path: profilesPath,
    authoritative: authoritative as unknown as JsonObject | null,
    proxy: proxy as unknown as JsonObject | null,
    eval_cmd: evalCmd,
    eval_timeout_seconds: evalTimeoutSeconds,
    min_stall_steps: minStallSteps,
    theoretical_bound: theoreticalBound,
    calibration_repeats: calibrationRepeats,
    fork_on_verification_failure: forkOnVerificationFailure,
    fork_on_incumbent_regression: forkOnIncumbentRegression,
    settle_trigger: settleTrigger,
  };

  const projection: JsonObject = {
    enabled: true,
    source,
    node_id: nodeId,
    settle_trigger: settleTrigger,
    has_profiles_path: profilesPath !== null,
    has_inline_authoritative: authoritative !== null,
    has_eval_cmd: evalCmd !== null,
    eval_cmd_argc: evalCmd ? evalCmd.length : 0,
    eval_timeout_seconds: evalTimeoutSeconds,
    fork_on_verification_failure: forkOnVerificationFailure,
    fork_on_incumbent_regression: forkOnIncumbentRegression,
  };

  return {enabled: true, source, config: normalizedConfig, projection};
}

/** Resolve the unified effective Turn execution configuration across CLI and Goal policy. */
export function resolveTurnExecutionConfig(params: JsonObject): JsonObject {
  const policy = jsonObject(params.goal_policy);
  // Native Chat supplies the enrolled session state independently of user fold options.
  const longGoal = params.managed_goal_continuation === true
    || [policy?.workload_class, jsonObject(policy?.turn_execution)?.workload_class].some(isLongHorizonWorkload);
  const fold = resolveEffectiveFold(params, longGoal);
  const epoch = jsonObject(params.epoch_prefetch);
  // Budget inheritance cannot enable either mechanism or share a debug exemption.
  const longEpoch = epoch?.enabled === true && (
    longGoal || isLongHorizonWorkload(fold.semantic_unit_fold?.workload_class)
    || isLongHorizonWorkload(epoch.workload_class)
  );
  const epochPolicy = longEpoch ? {...epoch, workload_class: "long_horizon"} : epoch;
  if (longEpoch) normalizeStageThenSwapConfig(epochPolicy);
  const research = resolveEffectiveResearchMode(params);
  const active = fold.enabled || research.enabled;

  const projection: JsonObject = {
    schema_version: TURN_EXECUTION_CONFIG_SCHEMA,
    active,
    fold: {
      enabled: fold.enabled,
      mode: fold.mode,
      source: fold.source,
      high_watermark_ratio: fold.high_watermark_ratio,
      high_watermark_tokens: fold.high_watermark_tokens,
    },
    research_mode: research.projection,
  };

  return {
    schema_version: TURN_EXECUTION_CONFIG_SCHEMA,
    active,
    fold_mode: fold.mode,
    fold_source: fold.source,
    semantic_unit_fold: fold.semantic_unit_fold,
    ...(epochPolicy ? {epoch_prefetch: epochPolicy} : {}),
    research_mode_enabled: research.enabled,
    research_mode_source: research.source,
    research_mode: research.config,
    projection,
  };
}

/** Build a compact, bounded, public-safe Turn readback payload for a staged H2 counterfactual fork. */
export function projectResearchModeContextSlot(params: JsonObject): JsonObject {
  const pending = jsonObject(params.pending_fork);
  if (!pending || pending.status !== "staged_for_next_turn") {
    return {active: false, slot: null};
  }
  const brief = jsonObject(pending.counterfactual_fork_brief);
  if (!brief) {
    return {active: false, slot: null};
  }
  const rawMarkdown = typeof brief.prompt_markdown === "string" ? brief.prompt_markdown.trim() : "";
  if (!rawMarkdown) {
    return {active: false, slot: null};
  }
  const boundedMarkdown =
    rawMarkdown.length > MAX_RESEARCH_CONTEXT_MARKDOWN_CHARS
      ? `${rawMarkdown.slice(0, MAX_RESEARCH_CONTEXT_MARKDOWN_CHARS - 24).trimEnd()}\n...[bounded H2 brief]`
      : rawMarkdown;

  const rawDeadEnds = Array.isArray(pending.dead_end_ledger_entries) ? pending.dead_end_ledger_entries : [];
  const boundedDeadEnds: JsonObject[] = [];
  for (const raw of rawDeadEnds.slice(-12)) {
    const item = jsonObject(raw);
    if (!item) continue;
    boundedDeadEnds.push({
      checkpoint_id: typeof item.checkpoint_id === "string" ? item.checkpoint_id : null,
      todo_id: typeof item.todo_id === "string" ? item.todo_id : null,
      trigger: typeof item.trigger === "string" ? item.trigger : null,
      verification_passed: typeof item.verification_passed === "boolean" ? item.verification_passed : null,
      candidate_authoritative_value:
        typeof item.candidate_authoritative_value === "number" ? item.candidate_authoritative_value : null,
      restored_authoritative_value:
        typeof item.restored_authoritative_value === "number" ? item.restored_authoritative_value : null,
      mechanism_family: typeof item.mechanism_family === "string" ? item.mechanism_family : null,
    });
  }

  return {
    active: true,
    slot: {
      schema_version: "loopx_research_mode_fork_context_v0",
      node_id: typeof pending.node_id === "string" ? pending.node_id : DEFAULT_RESEARCH_NODE_ID,
      source_turn_key: typeof pending.source_turn_key === "string" ? pending.source_turn_key : null,
      checkpoint_id: typeof pending.checkpoint_id === "string" ? pending.checkpoint_id : null,
      ratchet_trigger: typeof pending.ratchet_trigger === "string" ? pending.ratchet_trigger : null,
      ratchet_disposition: typeof pending.ratchet_disposition === "string" ? pending.ratchet_disposition : null,
      workspace_restored: pending.workspace_restored === true,
      restored_tree_oid: typeof pending.restored_tree_oid === "string" ? pending.restored_tree_oid : null,
      anchor_checkpoint_id: typeof brief.anchor_checkpoint_id === "string" ? brief.anchor_checkpoint_id : null,
      anchor_authoritative_value:
        typeof brief.anchor_authoritative_value === "number" ? brief.anchor_authoritative_value : null,
      dead_end_count:
        typeof brief.dead_end_count === "number" ? brief.dead_end_count : boundedDeadEnds.length,
      dead_end_ledger: boundedDeadEnds,
      prompt_markdown: boundedMarkdown,
    },
  };
}

/** Project one unified, public-safe startup effective configuration readback
 * shared by CLI `loopx turn run-once` preview and Workbench Controller/Worker preview.
 * Pure & deterministic: binds startup fingerprint, HostCapabilities Fold tier vs
 * KeepRaw fallback, and Git worktree rollback vs non-Git workspace degradation. */
export function projectEffectiveLaunchConfiguration(params: JsonObject): JsonObject {
  const rawFingerprint = params.role_launch_fingerprint;
  let startupFingerprint: string | null = null;
  if (rawFingerprint !== undefined && rawFingerprint !== null) {
    if (typeof rawFingerprint !== "string" || !SHA256_HEX_RE.test(rawFingerprint)) {
      throw new EffectRuntimeRequestError("role_launch_fingerprint must be a 64-character lowercase hex SHA-256");
    }
    startupFingerprint = rawFingerprint;
  }

  const hostCaps = jsonObject(params.host_capabilities);
  const hostId = hostCaps && typeof hostCaps.host_id === "string" && hostCaps.host_id.trim()
    ? hostCaps.host_id.trim() : null;
  const hostTier = hostCaps && typeof hostCaps.integration_tier === "string" && hostCaps.integration_tier.trim()
    ? hostCaps.integration_tier.trim() : null;
  const rawCaps = hostCaps && Array.isArray(hostCaps.supported_capabilities) ? hostCaps.supported_capabilities : [];
  const supportedCaps = rawCaps.filter((item): item is string => typeof item === "string");
  const hostSupportsFold = supportedCaps.some(flag => FOLD_CAPABILITY_FLAGS.has(flag));

  const execProj = jsonObject(params.turn_execution_config);
  const foldProj = execProj ? jsonObject(execProj.fold) : null;
  const configuredMode = resolveFoldModeValue(foldProj?.mode, "turn_execution_config.fold.mode") ?? "off";
  const foldSource = foldProj && typeof foldProj.source === "string" && foldProj.source.trim()
    ? foldProj.source.trim() : "default";
  const highWatermarkRatio = optionalBoundedNumber(
    foldProj?.high_watermark_ratio, "turn_execution_config.fold.high_watermark_ratio", 0, 1, {exclusiveMin: true},
  );
  const highWatermarkTokens = optionalBoundedInt(
    foldProj?.high_watermark_tokens, "turn_execution_config.fold.high_watermark_tokens", 1, 10_000_000,
  );

  let effectiveMode: "keep_raw" | "high_watermark";
  let keepRawFallback: boolean;
  let fallbackReason: "fold_disabled" | "host_unsupported" | null;
  if (configuredMode === "high_watermark" && hostSupportsFold) {
    effectiveMode = "high_watermark";
    keepRawFallback = false;
    fallbackReason = null;
  } else if (configuredMode === "high_watermark") {
    effectiveMode = "keep_raw";
    keepRawFallback = true;
    fallbackReason = "host_unsupported";
  } else {
    effectiveMode = "keep_raw";
    keepRawFallback = true;
    fallbackReason = "fold_disabled";
  }

  if (typeof params.workspace_is_git_repo !== "boolean") {
    throw new EffectRuntimeRequestError("workspace_is_git_repo must be a boolean");
  }
  const workspaceIsGitRepo = params.workspace_is_git_repo;

  return {
    schema_version: EFFECTIVE_LAUNCH_CONFIG_SCHEMA,
    startup_fingerprint: startupFingerprint,
    startup_fingerprint_short: startupFingerprint ? startupFingerprint.slice(0, 12) : null,
    fold: {
      configured_mode: configuredMode,
      effective_mode: effectiveMode,
      source: foldSource,
      host_id: hostId,
      host_tier: hostTier,
      host_supports_fold: hostSupportsFold,
      keep_raw_fallback: keepRawFallback,
      fallback_reason: fallbackReason,
      high_watermark_ratio: highWatermarkRatio,
      high_watermark_tokens: highWatermarkTokens,
    },
    workspace_isolation: {
      mode: workspaceIsGitRepo ? "git_worktree" : "non_git_degraded",
      rollback_safe: workspaceIsGitRepo,
      non_git_degraded: !workspaceIsGitRepo,
    },
  };
}
