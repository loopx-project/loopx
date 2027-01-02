import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  EXECUTION_PROFILE_REQUEST_SCHEMA,
  EXECUTION_PROFILE_RESULT_SCHEMA,
  evaluateExecutionProfilePolicy,
} from "../../loopx/control_plane/turn_driver/execution_profile_policy.ts";

const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"];

test("resolve_profile honors explicit > canonical env > legacy env > product default", () => {
  const defaults = evaluateExecutionProfilePolicy({
    schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
    operation: "resolve_profile",
    env: {},
    provider: null,
    model: null,
    reasoning_effort: null,
    supported_efforts: EFFORTS,
  });
  assert.equal(defaults.schema_version, EXECUTION_PROFILE_RESULT_SCHEMA);
  const p0 = defaults.profile as Record<string, unknown>;
  assert.equal(p0.provider, "deepseek-official");
  assert.equal(p0.provider_source, "product_default");
  assert.equal(p0.model, "deepseek-flash");
  assert.equal(p0.reasoning_effort, "high");
  assert.equal(p0.reasoning_effort_supported, true);

  const legacyAndCanonical = evaluateExecutionProfilePolicy({
    schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
    operation: "resolve_profile",
    env: {
      DSH_PROVIDER: "\u00a0legacy-provider\u00a0",
      LOOPX_TURN_MODEL: "  canonical-model  ",
      DSH_MODEL: "legacy-model",
      LOOPX_TURN_REASONING_EFFORT: "unsupported-effort",
    },
    provider: null,
    model: null,
    reasoning_effort: null,
    supported_efforts: EFFORTS,
  }).profile as Record<string, unknown>;
  assert.equal(legacyAndCanonical.provider, "legacy-provider");
  assert.equal(legacyAndCanonical.provider_source, "env_override");
  assert.equal(legacyAndCanonical.provider_env_var, "DSH_PROVIDER");
  assert.equal(legacyAndCanonical.model, "canonical-model");
  assert.equal(legacyAndCanonical.model_env_var, "LOOPX_TURN_MODEL");
  assert.equal(legacyAndCanonical.reasoning_effort, "unsupported-effort");
  assert.equal(legacyAndCanonical.reasoning_effort_supported, false);

  const explicit = evaluateExecutionProfilePolicy({
    schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
    operation: "resolve_profile",
    env: {LOOPX_TURN_PROVIDER: "env-provider", LOOPX_TURN_MODEL: "env-model"},
    provider: "cli-provider",
    model: "cli-model",
    reasoning_effort: "medium",
    supported_efforts: EFFORTS,
  }).profile as Record<string, unknown>;
  assert.equal(explicit.provider, "cli-provider");
  assert.equal(explicit.provider_source, "explicit_argument");
  assert.equal(explicit.provider_env_var, "");
  assert.equal(explicit.model, "cli-model");
  assert.equal(explicit.reasoning_effort, "medium");
  assert.equal(explicit.reasoning_effort_supported, true);
});

test("format_profile_line, unavailable_reason, and validate_reasoning_effort match contract", () => {
  const defaultLine = evaluateExecutionProfilePolicy({
    schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
    operation: "format_profile_line",
    provider: "deepseek-official",
    model: "deepseek-flash",
    reasoning_effort: "high",
  });
  assert.equal(defaultLine.line, "deepseek-flash@high");

  const customLine = evaluateExecutionProfilePolicy({
    schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
    operation: "format_profile_line",
    provider: "custom-provider",
    model: "deepseek-flash",
    reasoning_effort: "low",
  });
  assert.equal(customLine.line, "custom-provider/deepseek-flash@low");

  assert.equal(
    evaluateExecutionProfilePolicy({
      schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
      operation: "unavailable_reason",
      reasoning_effort_supported: false,
    }).reason,
    "invalid_reasoning_effort",
  );
  assert.equal(
    evaluateExecutionProfilePolicy({
      schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
      operation: "unavailable_reason",
      reasoning_effort_supported: true,
    }).reason,
    null,
  );

  assert.equal(
    evaluateExecutionProfilePolicy({
      schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
      operation: "validate_reasoning_effort",
      effort: "xhigh",
      supported_efforts: EFFORTS,
    }).effort,
    "xhigh",
  );
  assert.throws(
    () =>
      evaluateExecutionProfilePolicy({
        schema_version: EXECUTION_PROFILE_REQUEST_SCHEMA,
        operation: "validate_reasoning_effort",
        effort: "turbo",
        supported_efforts: EFFORTS,
      }),
    /unsupported reasoning effort 'turbo'; expected one of none, minimal/,
  );
});
