/** Single TypeScript owner for managed execution profile resolution and formatting. */
import {stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const EXECUTION_PROFILE_REQUEST_SCHEMA =
  "turn_driver_execution_profile_request_v0";
export const EXECUTION_PROFILE_RESULT_SCHEMA =
  "turn_driver_execution_profile_result_v0";

export const MANAGED_EXECUTION_PROFILE_SCHEMA_VERSION =
  "managed_execution_profile_v0";
export const MANAGED_PROVIDER_DEFAULT = "deepseek-official";
export const MANAGED_MODEL_DEFAULT = "deepseek-flash";
export const MANAGED_REASONING_EFFORT_DEFAULT = "high";

export const PROVIDER_ENV_VAR = "LOOPX_TURN_PROVIDER";
export const MODEL_ENV_VAR = "LOOPX_TURN_MODEL";
export const REASONING_EFFORT_ENV_VAR = "LOOPX_TURN_REASONING_EFFORT";
export const LEGACY_PROVIDER_ENV_VAR = "DSH_PROVIDER";
export const LEGACY_MODEL_ENV_VAR = "DSH_MODEL";

export const PROFILE_SOURCE_PRODUCT_DEFAULT = "product_default";
export const PROFILE_SOURCE_ENV_OVERRIDE = "env_override";
export const PROFILE_SOURCE_EXPLICIT_ARGUMENT = "explicit_argument";
export const INVALID_REASONING_EFFORT = "invalid_reasoning_effort";

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function optionalString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

function requireStringList(value: unknown, label: string): string[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  return value.map((item, idx) => requireString(item, `${label}[${idx}]`));
}

function normalizedEnvText(raw: string | null): string | null {
  if (raw === null) return null;
  const trimmed = stripPythonWhitespace(raw);
  return trimmed.length > 0 ? trimmed : null;
}

function resolveField(options: {
  defaultValue: string;
  envVar: string;
  envValue: string | null;
  legacyEnvVar: string | null;
  legacyEnvValue: string | null;
}): {value: string; source: string; envVar: string} {
  const explicit = normalizedEnvText(options.envValue);
  if (explicit !== null) {
    return {
      value: explicit,
      source: PROFILE_SOURCE_ENV_OVERRIDE,
      envVar: options.envVar,
    };
  }
  if (options.legacyEnvVar !== null) {
    const legacy = normalizedEnvText(options.legacyEnvValue);
    if (legacy !== null) {
      return {
        value: legacy,
        source: PROFILE_SOURCE_ENV_OVERRIDE,
        envVar: options.legacyEnvVar,
      };
    }
  }
  return {
    value: options.defaultValue,
    source: PROFILE_SOURCE_PRODUCT_DEFAULT,
    envVar: "",
  };
}

function pySingleQuotedRepr(value: string): string {
  const hasSingle = value.includes("'");
  const hasDouble = value.includes('"');
  const quote = hasSingle && !hasDouble ? '"' : "'";
  let out = quote;
  for (let i = 0; i < value.length; i += 1) {
    const ch = value[i];
    if (ch === "\\") out += "\\\\";
    else if (ch === "\n") out += "\\n";
    else if (ch === "\r") out += "\\r";
    else if (ch === "\t") out += "\\t";
    else if (ch === quote) out += `\\${quote}`;
    else out += ch;
  }
  out += quote;
  return out;
}

function handleResolveProfile(params: JsonObject): JsonObject {
  const envRaw = params.env;
  if (!isRecord(envRaw)) {
    throw new EffectRuntimeRequestError("env must be an object");
  }
  const supportedEfforts = requireStringList(
    params.supported_efforts,
    "supported_efforts",
  );
  const explicitProvider = optionalString(params.provider, "provider");
  const explicitModel = optionalString(params.model, "model");
  const explicitEffort = optionalString(
    params.reasoning_effort,
    "reasoning_effort",
  );

  let provider = resolveField({
    defaultValue: MANAGED_PROVIDER_DEFAULT,
    envVar: PROVIDER_ENV_VAR,
    envValue: optionalString(envRaw[PROVIDER_ENV_VAR], `env.${PROVIDER_ENV_VAR}`),
    legacyEnvVar: LEGACY_PROVIDER_ENV_VAR,
    legacyEnvValue: optionalString(
      envRaw[LEGACY_PROVIDER_ENV_VAR],
      `env.${LEGACY_PROVIDER_ENV_VAR}`,
    ),
  });
  let model = resolveField({
    defaultValue: MANAGED_MODEL_DEFAULT,
    envVar: MODEL_ENV_VAR,
    envValue: optionalString(envRaw[MODEL_ENV_VAR], `env.${MODEL_ENV_VAR}`),
    legacyEnvVar: LEGACY_MODEL_ENV_VAR,
    legacyEnvValue: optionalString(
      envRaw[LEGACY_MODEL_ENV_VAR],
      `env.${LEGACY_MODEL_ENV_VAR}`,
    ),
  });
  let effort = resolveField({
    defaultValue: MANAGED_REASONING_EFFORT_DEFAULT,
    envVar: REASONING_EFFORT_ENV_VAR,
    envValue: optionalString(
      envRaw[REASONING_EFFORT_ENV_VAR],
      `env.${REASONING_EFFORT_ENV_VAR}`,
    ),
    legacyEnvVar: null,
    legacyEnvValue: null,
  });

  if (explicitProvider) {
    provider = {
      value: explicitProvider,
      source: PROFILE_SOURCE_EXPLICIT_ARGUMENT,
      envVar: "",
    };
  }
  if (explicitModel) {
    model = {
      value: explicitModel,
      source: PROFILE_SOURCE_EXPLICIT_ARGUMENT,
      envVar: "",
    };
  }
  if (explicitEffort) {
    effort = {
      value: explicitEffort,
      source: PROFILE_SOURCE_EXPLICIT_ARGUMENT,
      envVar: "",
    };
  }

  return {
    schema_version: EXECUTION_PROFILE_RESULT_SCHEMA,
    profile: {
      schema_version: MANAGED_EXECUTION_PROFILE_SCHEMA_VERSION,
      provider: provider.value,
      provider_source: provider.source,
      provider_env_var: provider.envVar,
      model: model.value,
      model_source: model.source,
      model_env_var: model.envVar,
      reasoning_effort: effort.value,
      reasoning_effort_source: effort.source,
      reasoning_effort_env_var: effort.envVar,
      reasoning_effort_supported: supportedEfforts.includes(effort.value),
    },
  };
}

function handleFormatProfileLine(params: JsonObject): JsonObject {
  const provider = optionalString(params.provider, "provider") ?? "";
  const model = optionalString(params.model, "model") ?? "";
  const effort = optionalString(params.reasoning_effort, "reasoning_effort") ?? "";
  const line =
    provider && provider !== MANAGED_PROVIDER_DEFAULT
      ? `${provider}/${model}@${effort}`
      : `${model}@${effort}`;
  return {
    schema_version: EXECUTION_PROFILE_RESULT_SCHEMA,
    line,
  };
}

function handleUnavailableReason(params: JsonObject): JsonObject {
  const supported = params.reasoning_effort_supported;
  if (supported !== null && supported !== undefined && typeof supported !== "boolean") {
    throw new EffectRuntimeRequestError(
      "reasoning_effort_supported must be a boolean or null",
    );
  }
  return {
    schema_version: EXECUTION_PROFILE_RESULT_SCHEMA,
    reason: supported === false ? INVALID_REASONING_EFFORT : null,
  };
}

function handleValidateReasoningEffort(params: JsonObject): JsonObject {
  const effort = requireString(params.effort, "effort");
  const supportedEfforts = requireStringList(
    params.supported_efforts,
    "supported_efforts",
  );
  if (!supportedEfforts.includes(effort)) {
    throw new EffectRuntimeRequestError(
      `unsupported reasoning effort ${pySingleQuotedRepr(effort)}; expected one of ${supportedEfforts.join(", ")}`,
    );
  }
  return {
    schema_version: EXECUTION_PROFILE_RESULT_SCHEMA,
    effort,
  };
}

export function evaluateExecutionProfilePolicy(params: JsonObject): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== EXECUTION_PROFILE_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `turn_driver.execution_profile.resolve requires schema_version=${EXECUTION_PROFILE_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "resolve_profile") {
    return handleResolveProfile(params);
  }
  if (operation === "format_profile_line") {
    return handleFormatProfileLine(params);
  }
  if (operation === "unavailable_reason") {
    return handleUnavailableReason(params);
  }
  if (operation === "validate_reasoning_effort") {
    return handleValidateReasoningEffort(params);
  }
  throw new EffectRuntimeRequestError(
    `unsupported turn_driver.execution_profile.resolve operation: ${String(operation)}`,
  );
}
