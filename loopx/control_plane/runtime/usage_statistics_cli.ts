import { configure, configureContext, inspect, observe, UsageContextInputError } from "./usage_statistics.ts";
import { profileFeature } from "./usage_statistics_installation_contract.ts";
import { durationBucket, FEATURES, object } from "./usage_statistics_contract.ts";
import type { Context } from "./usage_statistics.ts";
import type { Counter } from "./usage_statistics_contract.ts";
import { resultDiagnostic, usageContext } from "./usage_statistics_diagnostics.ts";

import type { GoalObservation } from "./usage_statistics_goal_contract.ts";
import { validGoalObservation, hostCategory } from "./usage_statistics_goal_contract.ts";

import { validCycle } from "./usage_statistics_cycles.ts";
import { EffectRuntimeLockTimeoutError } from "../effect_runtime_errors.ts";

try {
  let input = "";
  for await (const chunk of process.stdin) {
    input += chunk;
    if (input.length > 4096) throw new Error("usage_request_too_large");
  }
  const request: unknown = JSON.parse(input);
  if (!object(request) || typeof request.path !== "string" || !request.path.trim() || request.path.includes("\0") || !object(request.facts)) throw new Error("usage_request_invalid");
  const ctx: Context = { env: process.env, version: String(request.facts.version), python: String(request.facts.python), channel: String(request.facts.channel) };
  let result: unknown;
  if (request.action === "status") result = await inspect(request.path, ctx);
  else if (request.action === "context") result = await configureContext(request.path, ctx, request.context);
  else if (request.action === "enable" || request.action === "disable" || request.action === "acknowledge") {
    result = await configure(request.path, ctx, request.action, request.notice);
  } else if (request.action === "start") {
    result = await observe(request.path, ctx, String(request.generation), null);
  } else if (request.action === "cycle" && validCycle(request.observation, Date.now())) {
    result = await observe(request.path, ctx, String(request.generation), null, undefined, undefined, request.observation);
  } else if (request.action === "goal" && object(request.observation) && validGoalObservation({ ...request.observation, host: hostCategory(request.observation.host) }, Date.now())) {
    result = await observe(request.path, ctx, String(request.generation), null, undefined, { ...request.observation, host: hostCategory(request.observation.host) } as GoalObservation);
  } else if (request.action === "observe" && typeof request.feature === "string"
    && typeof request.elapsed_ms === "number" && Number.isFinite(request.elapsed_ms) && request.elapsed_ms >= 0) {
    const feature = (FEATURES as readonly unknown[]).includes(request.feature) ? request.feature : "other";
    if (typeof request.exit_code === "number" && Number.isInteger(request.exit_code)) {
      const measuredFeature = profileFeature(request.feature);
      result = await observe(request.path, ctx, String(request.generation), null, undefined, undefined, undefined, {
        feature: measuredFeature, ...resultDiagnostic(measuredFeature, request.operation, request.result_facts, request.exit_code, request.failure),
        duration: durationBucket(request.elapsed_ms), count: 1, version: ctx.version,
        activity_day: typeof request.activity_day === "string" ? request.activity_day : new Date().toISOString().slice(0, 10), context: usageContext(ctx.env.LOOPX_USAGE_CONTEXT),
      }, profileFeature(request.feature));
    } else {
      result = await observe(request.path, ctx, String(request.generation), {
        feature, outcome: request.outcome, error: request.error, duration: durationBucket(request.elapsed_ms), count: 1,
      } as Counter, undefined, undefined, undefined, undefined, profileFeature(request.feature));
    }
  } else throw new Error("usage_request_invalid");
  process.stdout.write(JSON.stringify(result) + "\n");
} catch (error) {
  // No environment, source paths or exception text in the diagnostic contract.
  process.stdout.write(JSON.stringify({ error: error instanceof UsageContextInputError
    ? "usage_context_invalid" : error instanceof EffectRuntimeLockTimeoutError
      ? error.code : "usage_statistics_unavailable" }) + "\n");
  process.exitCode = 1;
}
