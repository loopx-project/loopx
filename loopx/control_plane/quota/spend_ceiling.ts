/** Owner spend-ceiling policy and the M0 preview/readback seam.
 *
 * The policy record is additive: without it nothing here runs against a real
 * goal, and admission is unchanged. The pure decision below is the same one the
 * RFC requires for M1; M0 exposes preview only, so a caller can compare observed
 * spend and a launch bound before any enforcement exists.
 */
import {readFile} from "node:fs/promises";
import type {JsonObject} from "../effect_program.ts";
import {atomicWriteJson, withFileMutationLock} from "../effect_runtime_io.ts";
import {EffectRuntimeConflictError, EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  requireBoolean,
  requireInteger,
  requireJsonObject,
  requireNonEmptyString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import {schedulerStatePath} from "../scheduler/state_store.ts";

export const SPEND_CEILING_SCHEMA = "spend_ceiling_store_v0";
export const SPEND_CEILING_RESULT_SCHEMA = "spend_ceiling_result_v0";
export const SPEND_CEILING_DECISION_SCHEMA = "spend_ceiling_decision_v0";

export type SpendUnit = "tokens" | "usd";
export type SpendMode = "hard" | "soft";
export type SpendWindow = "24h" | "7d";
export type UnknownSpend = "deny" | "admit_with_warning";
export type SpendReason =
  | "within_ceiling"
  | "spend_ceiling_exceeded"
  | "spend_measurement_unreadable"
  | "spend_price_unknown"
  | "spend_launch_bound_unavailable"
  | "unconfigured";

type Rule = {
  goal_id: string;
  agent_id: string | null;
  unit: SpendUnit;
  mode: SpendMode;
  window: SpendWindow;
  amount: number;
  unknown_spend: UnknownSpend;
  revision: number;
  owner_reference: string;
};
type Store = {
  schema_version: typeof SPEND_CEILING_SCHEMA;
  goal_id: string;
  revision: number;
  rules: Rule[];
};

const fail = (message: string): never => {
  throw new EffectRuntimeRequestError(message, "spend_ceiling_invalid");
};
const conflict = (message: string): never => {
  throw new EffectRuntimeConflictError(message, "spend_ceiling_revision_conflict");
};
function text(value: unknown, name: string): string {
  const s = requireNonEmptyString(value, name).trim();
  if (!s || s.length > 256 || /[\u0000-\u001f]/.test(s)) fail(`${name} is invalid`);
  return s;
}
function nonNegative(value: unknown, name: string): number {
  const n = requireInteger(value, name);
  if (!Number.isSafeInteger(n) || n < 0) fail(`${name} must be a non-negative safe integer`);
  return n;
}
function positiveAmount(value: unknown, unit: SpendUnit): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) {
    fail("amount must be a positive finite number");
  }
  if (unit === "tokens" && !Number.isSafeInteger(value)) {
    fail("token amount must be a safe integer");
  }
  return value;
}
function unit(value: unknown): SpendUnit {
  return requireStringLiteral(value, ["tokens", "usd"] as const, "unit");
}
function mode(value: unknown): SpendMode {
  return requireStringLiteral(value, ["hard", "soft"] as const, "mode");
}
function windowOf(value: unknown): SpendWindow {
  return requireStringLiteral(value, ["24h", "7d"] as const, "window");
}
function unknownSpend(value: unknown): UnknownSpend {
  return requireStringLiteral(value, ["deny", "admit_with_warning"] as const, "unknown_spend");
}

export function spendCeilingStorePath(runtimeRoot: string, goalId: string): string {
  return schedulerStatePath(runtimeRoot, {
    goalId,
    agentId: "owner-policy",
    surface: "quota",
    stateKey: "spend-ceiling-v0",
  });
}

function decode(value: unknown, goal: string): Store {
  const p = requireJsonObject(value, "spend ceiling store");
  if (p.schema_version !== SPEND_CEILING_SCHEMA || p.goal_id !== goal) {
    fail("spend ceiling store identity/schema mismatch");
  }
  const revision = nonNegative(p.revision, "revision");
  if (!Array.isArray(p.rules)) fail("spend ceiling rules must be an array");
  const seen = new Set<string>();
  const rules = (p.rules as unknown[]).map(raw => {
    const r = requireJsonObject(raw, "rule");
    if (r.goal_id !== goal) fail("spend ceiling rule goal does not match the store");
    const agentId = r.agent_id == null ? null : text(r.agent_id, "agent_id");
    const k = agentId ?? "";
    if (seen.has(k)) fail("duplicate spend ceiling scope");
    seen.add(k);
    const ruleRevision = nonNegative(r.revision, "rule revision");
    if (ruleRevision > revision) fail("rule revision exceeds configuration revision");
    const u = unit(r.unit);
    return {
      goal_id: goal,
      agent_id: agentId,
      unit: u,
      mode: mode(r.mode),
      window: windowOf(r.window),
      amount: positiveAmount(r.amount, u),
      unknown_spend: unknownSpend(r.unknown_spend),
      revision: ruleRevision,
      owner_reference: text(r.owner_reference, "owner_reference"),
    };
  });
  return {schema_version: SPEND_CEILING_SCHEMA, goal_id: goal, revision, rules};
}

async function load(path: string, goal: string): Promise<Store> {
  try {
    return decode(JSON.parse(await readFile(path, "utf8")), goal);
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code !== "ENOENT") throw e;
    return {schema_version: SPEND_CEILING_SCHEMA, goal_id: goal, revision: 0, rules: []};
  }
}

export function applicableSpendRule(rules: Rule[], agentId: string | null): Rule | null {
  const exact = rules.find(r => r.agent_id !== null && r.agent_id === agentId);
  if (exact) return exact;
  return rules.find(r => r.agent_id === null) ?? null;
}

export type SpendObservation = {
  unit: SpendUnit;
  observed: number;
  coverage: "complete" | "partial" | "unreadable";
};

export type SpendLaunchBound = {
  unit: SpendUnit;
  amount: number;
  source: string;
  readback_id: string;
};

export type SpendDecision = {
  schema_version: typeof SPEND_CEILING_DECISION_SCHEMA;
  goal_id: string;
  agent_id: string | null;
  decision: "admit" | "deny";
  reason_code: SpendReason;
  mode: SpendMode | null;
  unit: SpendUnit | null;
  window: SpendWindow | null;
  ceiling: number | null;
  observed: number | null;
  coverage: string;
  launch_bound: number | null;
  headroom_before: number | null;
  warning: string | null;
};

/** The pure admission calculation. M0 previews it; M1 will persist it. */
export function evaluateSpendDecision(input: {
  goalId: string;
  agentId: string | null;
  rule: Rule | null;
  observation: SpendObservation | null;
  launchBound: SpendLaunchBound | null;
}): SpendDecision {
  const base: SpendDecision = {
    schema_version: SPEND_CEILING_DECISION_SCHEMA,
    goal_id: input.goalId,
    agent_id: input.agentId,
    decision: "admit",
    reason_code: "unconfigured",
    mode: null,
    unit: null,
    window: null,
    ceiling: null,
    observed: null,
    coverage: "unknown",
    launch_bound: null,
    headroom_before: null,
    warning: null,
  };
  const rule = input.rule;
  if (!rule) return base;
  const configured: SpendDecision = {
    ...base,
    mode: rule.mode,
    unit: rule.unit,
    window: rule.window,
    ceiling: rule.amount,
  };
  const observation = input.observation;
  const headroom = observation ? rule.amount - observation.observed : null;
  const withHeadroom = {...configured, observed: observation?.observed ?? null,
    coverage: observation?.coverage ?? "unknown", headroom_before: headroom};
  if (!observation || observation.coverage === "unreadable") {
    if (rule.unknown_spend === "admit_with_warning") {
      return {...withHeadroom, decision: "admit", reason_code: "within_ceiling",
        warning: "spend_measurement_unreadable"};
    }
    return {...withHeadroom, decision: "deny", reason_code: "spend_measurement_unreadable"};
  }
  if (observation.unit !== rule.unit) {
    return {...withHeadroom, decision: "deny", reason_code: "spend_measurement_unreadable"};
  }
  if (rule.unit === "usd" && observation.coverage === "partial") {
    return {...withHeadroom, decision: "deny", reason_code: "spend_price_unknown"};
  }
  if (observation.observed >= rule.amount) {
    return {...withHeadroom, decision: "deny", reason_code: "spend_ceiling_exceeded",
      headroom_before: 0};
  }
  if (rule.mode === "soft") {
    return {...withHeadroom, decision: "admit", reason_code: "within_ceiling"};
  }
  const bound = input.launchBound;
  if (!bound || bound.unit !== rule.unit) {
    return {...withHeadroom, decision: "deny", reason_code: "spend_launch_bound_unavailable"};
  }
  if (observation.observed + bound.amount > rule.amount) {
    return {...withHeadroom, decision: "deny", reason_code: "spend_ceiling_exceeded"};
  }
  return {...withHeadroom, decision: "admit", reason_code: "within_ceiling",
    launch_bound: bound.amount};
}

function observation(value: unknown, ruleUnit: SpendUnit | null): SpendObservation | null {
  if (value == null) return null;
  const p = requireJsonObject(value, "observed spend");
  const u = unit(p.unit);
  if (ruleUnit && u !== ruleUnit) fail("observed unit does not match the ceiling unit");
  const coverage = requireStringLiteral(p.coverage, ["complete", "partial", "unreadable"] as const,
    "observation coverage");
  const observed = p.observed;
  if (typeof observed !== "number" || !Number.isFinite(observed) || observed < 0) {
    fail("observed spend must be a non-negative finite number");
  }
  return {unit: u, observed, coverage};
}

function launchBound(value: unknown, ruleUnit: SpendUnit | null): SpendLaunchBound | null {
  if (value == null) return null;
  const p = requireJsonObject(value, "launch bound");
  const u = unit(p.unit);
  if (ruleUnit && u !== ruleUnit) fail("launch bound unit does not match the ceiling unit");
  const amount = p.amount;
  if (typeof amount !== "number" || !Number.isFinite(amount) || amount <= 0) {
    fail("launch bound amount must be positive");
  }
  return {
    unit: u,
    amount,
    source: text(p.source, "launch bound source"),
    readback_id: text(p.readback_id, "launch bound readback_id"),
  };
}

function scope(p: JsonObject, goal: string): {goal_id: string; agent_id: string | null} {
  const g = text(p.goal_id, "goal_id");
  if (g !== goal) fail("goal_id does not match the store goal");
  return {goal_id: g, agent_id: p.agent_id == null ? null : text(p.agent_id, "agent_id")};
}

function projection(store: Store, s: {goal_id: string; agent_id: string | null}): JsonObject {
  const rule = applicableSpendRule(store.rules, s.agent_id);
  return {
    schema_version: SPEND_CEILING_RESULT_SCHEMA,
    goal_id: store.goal_id,
    agent_id: s.agent_id,
    configuration_revision: store.revision,
    configured: rule !== null,
    rule: rule
      ? {
        unit: rule.unit, mode: rule.mode, window: rule.window, amount: rule.amount,
        unknown_spend: rule.unknown_spend, revision: rule.revision,
        owner_reference: rule.owner_reference,
      }
      : null,
    enforcement: "preview_only",
  };
}

/** Read, configure (exact-revision CAS) or preview. Never runs admission. */
export async function manageSpendCeiling(p: JsonObject): Promise<JsonObject> {
  const operation = requireStringLiteral(p.operation, ["read", "configure", "preview"] as const, "operation");
  const goal = text(p.goal_id, "goal_id");
  const root = requireNonEmptyString(p.runtime_root, "runtime_root");
  const s = scope(p, goal);
  const path = spendCeilingStorePath(root, goal);
  const act = async (): Promise<JsonObject> => {
    const store = await load(path, goal);
    if (operation === "read") return projection(store, s);
    const current = applicableSpendRule(store.rules, s.agent_id);
    const existing = store.rules.find(r => r.agent_id === s.agent_id) ?? null;
    if (operation === "preview") {
      const ru = current ? current.unit : null;
      const decision = evaluateSpendDecision({
        goalId: goal,
        agentId: s.agent_id,
        rule: current,
        observation: observation(p.observed, ru),
        launchBound: launchBound(p.launch_bound, ru),
      });
      return {...projection(store, s), decision};
    }
    const expected = nonNegative(p.expected_revision, "expected_revision");
    if (expected !== store.revision) {
      conflict("configuration revision conflict; read current policy before changing it");
    }
    if (p.remove === true) {
      const rules = store.rules.filter(r => r.agent_id !== s.agent_id);
      store.rules = rules;
      store.revision++;
      if (p.execute === true) await atomicWriteJson(path, store);
      return {...projection(store, s), written: p.execute === true, preview: p.execute !== true};
    }
    const u = unit(p.unit);
    const m = mode(p.mode);
    const w = windowOf(p.window);
    const amount = positiveAmount(p.amount, u);
    const unknown = p.unknown_spend == null ? "deny" : unknownSpend(p.unknown_spend);
    const reference = text(p.owner_reference, "owner_reference");
    if (existing && (existing.unit !== u || amount < existing.amount)
        && p.approve_reduction !== true) {
      fail("lowering a spend ceiling requires explicit owner-approved reduction");
    }
    const rule: Rule = {...s, unit: u, mode: m, window: w, amount,
      unknown_spend: unknown, revision: store.revision + 1, owner_reference: reference};
    store.rules = [...store.rules.filter(r => r.agent_id !== s.agent_id), rule];
    store.revision++;
    if (p.execute === true) await atomicWriteJson(path, store);
    return {...projection(store, s), written: p.execute === true, preview: p.execute !== true};
  };
  return operation === "read" || p.execute !== true ? act() : withFileMutationLock(path, act);
}

export const __test = {decode, evaluateSpendDecision};
