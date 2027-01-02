/** Owner spend-ceiling policy and reservation lifecycle.
 *
 * The policy record is additive: without it nothing here runs against a real
 * goal, and existing quota admission is unchanged. M0 exposes preview and
 * readback; M1 adds the durable admit/settle/release seam. Wiring this seam into
 * the managed turn remains a separate caller-side integration.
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
  | "spend_measurement_incomplete"
  | "spend_price_unknown"
  | "spend_launch_bound_unit_mismatch"
  | "spend_launch_bound_unavailable"
  | "spend_launch_bound_replay_mismatch"
  | "spend_launch_already_issued"
  | "spend_launch_launcher_unqualified"
  | "spend_launch_policy_changed"
  | "spend_reservation_terminal"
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
type Reservation = {
  request_id: string;
  goal_id: string;
  agent_id: string | null;
  unit: SpendUnit;
  amount: number;
  state: "reserved" | "settled" | "released" | "breached";
  /** True only when the launch applied a real, same-unit upper bound. A soft
   * admission reserves a placeholder and has no bound to breach. */
  bounded: boolean;
  created_at: string;
  terminal_evidence: string | null;
  actual: number | null;
  /** The run whose authoritative usage row books this settlement. */
  run_id: string | null;
  /** False while the settlement's run is not yet visible in the measured
   * index; the actual amount keeps occupying headroom until it is, so a
   * preview can never count neither the hold nor the spend. */
  usage_visible: boolean;
  /** The typed decision that admitted this request. A replay of the same
   * request returns it unchanged instead of reconstructing a weaker answer. */
  decision: SpendDecision | null;
  /** The executable binding the first admission reserved this request
   * against. A replay must repeat it, not restate a larger launch budget. */
  launch_binding: SpendLaunchBound | null;
  /** Opaque identity of the launcher executable and unit this hold would
   * launch. A measured breach disqualifies that profile from later hard-mode
   * permits in the unit until the owner records requalification evidence. */
  launch_profile: LauncherProfile | null;
  /** Whether this hold's one launch permit has been handed out. Only a
   * `pending` hold may dispatch; once issued, another process cannot reuse
   * the same reservation for a second Host start even if the readback was
   * lost. Unknown historical records decode as `issued` (fail closed). */
  launch_dispatch: "pending" | "issued";
  /** The exact ceiling rule set the admission was evaluated against. A pending
   * permit is only valid while this snapshot still matches the current rules;
   * a policy change between admit and launch requires a fresh admission. */
  launch_policy: Record<string, RuleBinding> | null;
};
type Store = {
  schema_version: typeof SPEND_CEILING_SCHEMA;
  goal_id: string;
  revision: number;
  rules: Rule[];
  reservations: Reservation[];
  /** Bumped whenever a settled reservation releases its hold. An observation
   * read before that release cannot be paired with the newer store: it may
   * still exclude the run's usage while the hold no longer covers it. */
  settlement_revision: number;
  /** Launcher profiles that measured above their declared per-launch bound.
   * While a profile is listed here for a unit, that unit refuses new hard-mode
   * admission and refuses pending permits for it. Older stores have none. */
  launcher_qualifications: LauncherQualification[];
};

function fail(message: string): never {
  throw new EffectRuntimeRequestError(message, "spend_ceiling_invalid");
}
function conflict(message: string): never {
  throw new EffectRuntimeConflictError(message, "spend_ceiling_revision_conflict");
}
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
function nonNegativeSpend(value: unknown, unitValue: SpendUnit, name: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    fail(`${name} must be a non-negative finite number`);
  }
  if (unitValue === "tokens" && !Number.isSafeInteger(value)) {
    fail(`${name} must be a non-negative safe integer for tokens`);
  }
  return value;
}
function positiveAmount(value: unknown, unit: SpendUnit): number {
  const amount = nonNegativeSpend(value, unit, "amount");
  if (amount <= 0) fail("amount must be a positive finite number");
  return amount;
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

function launcherProfile(value: unknown, name: string): LauncherProfile {
  const p = requireJsonObject(value, name);
  return {id: text(p.id, `${name} id`), unit: unit(p.unit)};
}

function qualification(value: unknown): LauncherQualification {
  const p = requireJsonObject(value, "launcher qualification");
  const profileId = text(p.profile_id, "launcher qualification profile_id");
  const u = unit(p.unit);
  const b = requireJsonObject(p.breach, "launcher qualification breach");
  const breach = {
    reservation_id: text(b.reservation_id, "launcher breach reservation_id"),
    run_id: b.run_id == null ? null : text(b.run_id, "launcher breach run_id"),
    bound: nonNegativeSpend(b.bound, u, "launcher breach bound"),
    actual: nonNegativeSpend(b.actual, u, "launcher breach actual"),
    recorded_at: text(b.recorded_at, "launcher breach recorded_at"),
  };
  if (breach.actual <= breach.bound) {
    fail("launcher qualification requires actual spend above the bound");
  }
  let requalification: LauncherQualification["requalification"] = null;
  if (p.requalification != null) {
    const r = requireJsonObject(p.requalification, "launcher requalification");
    requalification = {
      owner_reference: text(r.owner_reference, "launcher requalification owner_reference"),
      evidence: text(r.evidence, "launcher requalification evidence"),
      requalified_at: text(r.requalified_at, "launcher requalification requalified_at"),
    };
  }
  return {profile_id: profileId, unit: u, breach, requalification};
}

function qualificationView(q: LauncherQualification): JsonObject {
  return {profile_id: q.profile_id, unit: q.unit, breach: q.breach,
    requalification: q.requalification};
}

/** True while the unit has any profile waiting for requalification. A bound
 * without a profile cannot prove it comes from another launcher, so it is
 * refused too; a managed Turn always carries the profile it will spawn. */
function launcherBlocked(store: Store, unitValue: SpendUnit,
  profile: LauncherProfile | null): boolean {
  const records = store.launcher_qualifications.filter(q =>
    q.unit === unitValue && q.requalification === null);
  if (profile === null) return records.length > 0;
  return records.some(q => q.profile_id === profile.id);
}

/** Admission gate: a hard-mode permit in a unit whose launcher profile is
 * disqualified is refused before any reservation is written. */
function launcherGate(store: Store, rules: Rule[], bound: SpendLaunchBound | null,
  decision: SpendDecision): SpendDecision {
  if (decision.decision !== "admit" || bound === null || bound.advisory) {
    return decision;
  }
  const hardRules = rules.filter(r => r.mode === "hard" && r.unit === bound.unit);
  if (hardRules.length === 0) return decision;
  if (!launcherBlocked(store, bound.unit, bound.launcher_profile ?? null)) {
    return decision;
  }
  const rule = hardRules[0];
  return {...decision, decision: "deny",
    reason_code: "spend_launch_launcher_unqualified",
    mode: rule.mode, unit: rule.unit, window: rule.window,
    ceiling: rule.amount, launch_bound: null, warning: null};
}

function recordLauncherBreach(store: Store, r: Reservation): void {
  const profile = r.launch_profile;
  if (profile === null) return;
  const record: LauncherQualification = {
    profile_id: profile.id,
    unit: r.unit,
    breach: {
      reservation_id: r.request_id,
      run_id: r.run_id,
      bound: r.amount,
      actual: r.actual ?? r.amount,
      recorded_at: new Date().toISOString(),
    },
    requalification: null,
  };
  store.launcher_qualifications = [
    ...store.launcher_qualifications.filter(q =>
      q.profile_id !== profile.id || q.unit !== r.unit),
    record,
  ];
}

export function spendCeilingStorePath(runtimeRoot: string, goalId: string): string {
  return schedulerStatePath(runtimeRoot, {
    goalId,
    agentId: "owner-policy",
    surface: "quota",
    stateKey: "spend-ceiling-v0",
  });
}

const SPEND_REASONS = [
  "within_ceiling",
  "spend_ceiling_exceeded",
  "spend_measurement_unreadable",
  "spend_measurement_incomplete",
  "spend_price_unknown",
  "spend_launch_bound_unit_mismatch",
  "spend_launch_bound_unavailable",
  "spend_launch_bound_replay_mismatch",
  "spend_launch_already_issued",
  "spend_launch_launcher_unqualified",
  "spend_launch_policy_changed",
  "spend_reservation_terminal",
  "unconfigured",
] as const;

function nullableNumber(value: unknown, name: string): number | null {
  if (value == null) return null;
  if (typeof value !== "number" || !Number.isFinite(value)) {
    fail(`${name} must be a finite number`);
  }
  return value;
}

/** Decode the decision saved with an admitted reservation. Only the identity,
 * verdict and typed fields are re-validated; the record is written by this
 * owner and only read back for replay. */
function storedDecision(value: unknown, goal: string, agentId: string | null): SpendDecision {
  const p = requireJsonObject(value, "reservation decision");
  if (p.schema_version !== SPEND_CEILING_DECISION_SCHEMA || p.goal_id !== goal) {
    fail("reservation decision identity/schema mismatch");
  }
  if ((p.agent_id ?? null) !== agentId) {
    fail("reservation decision scope does not match the reservation");
  }
  return {
    schema_version: SPEND_CEILING_DECISION_SCHEMA,
    goal_id: goal,
    agent_id: agentId,
    decision: requireStringLiteral(p.decision, ["admit", "deny"] as const, "decision"),
    reason_code: requireStringLiteral(p.reason_code, SPEND_REASONS, "reason_code"),
    mode: p.mode == null ? null : mode(p.mode),
    unit: p.unit == null ? null : unit(p.unit),
    window: p.window == null ? null : windowOf(p.window),
    ceiling: nullableNumber(p.ceiling, "ceiling"),
    observed: nullableNumber(p.observed, "observed"),
    coverage: text(p.coverage, "coverage"),
    launch_bound: nullableNumber(p.launch_bound, "launch_bound"),
    headroom_before: nullableNumber(p.headroom_before, "headroom_before"),
    warning: p.warning == null ? null : text(p.warning, "warning"),
  };
}

/** Per-run measured usage the caller just read from the authoritative index.
 * Only run ids of pending settlements are tracked, so the payload stays
 * bounded; this pins settlement occupancy to the same run instead of the
 * aggregate window total. */
type RunWindowMembership = Partial<Record<SpendWindow, boolean>>;

type VisibleRunUsageEntry = Partial<Record<SpendUnit, number>> & {
  agent_id?: string;
  // A separate owner claim can reject settlement, never attribute a legacy sample.
  writeback_agent_id?: string;
  owner_conflict?: boolean;
  windows?: RunWindowMembership;
};

type VisibleRunUsage = Record<string, VisibleRunUsageEntry>;

function visibleRunUsage(value: unknown): VisibleRunUsage {
  if (value == null) return {};
  const p = requireJsonObject(value, "visible run usage");
  const out: VisibleRunUsage = {};
  for (const [key, raw] of Object.entries(p)) {
    const runId = text(key, "run_id");
    const entry = requireJsonObject(raw, "visible run usage");
    const amounts: VisibleRunUsageEntry = {};
    if (entry.owner_conflict != null) amounts.owner_conflict = requireBoolean(entry.owner_conflict, "owner_conflict");
    if (entry.agent_id != null) amounts.agent_id = text(entry.agent_id, "run agent_id");
    if (entry.writeback_agent_id != null) amounts.writeback_agent_id = text(entry.writeback_agent_id, "run writeback agent_id");
    if (entry.tokens != null) {
      amounts.tokens = nonNegativeSpend(entry.tokens, "tokens", "run token usage");
    }
    if (entry.usd != null) {
      amounts.usd = nonNegativeSpend(entry.usd, "usd", "run cost usage");
    }
    if (entry.windows != null) {
      const windows = requireJsonObject(entry.windows, "run window membership");
      amounts.windows = {};
      for (const [name, inside] of Object.entries(windows)) {
        const w = windowOf(name);
        if (typeof inside !== "boolean") fail("run window membership must be boolean");
        amounts.windows[w] = inside;
      }
    }
    out[runId] = amounts;
  }
  return out;
}

// Goal reservations cover the entire Goal. Older host rows carry only a run ID.
function matchesRunOwner(r: Reservation, entry: VisibleRunUsageEntry | undefined): boolean {
  return !entry?.owner_conflict
    && (r.agent_id === null || entry?.agent_id === undefined || entry.agent_id === r.agent_id)
    && (r.agent_id === null || entry?.writeback_agent_id === undefined || entry.writeback_agent_id === r.agent_id);
}

function measuredAmount(usage: VisibleRunUsage, runId: string | null,
  unitValue: SpendUnit): number | null {
  if (runId === null) return null;
  const measured = usage[runId]?.[unitValue];
  return measured === undefined ? null : measured;
}

/** A settled reservation may release its hold only when one index view both
 * shows the run's row and already counts that usage in every rule total that
 * still contains it. Two separate reads could let a row land after the total
 * was measured: the run would look visible while the aggregate still excludes
 * it, and a hard ceiling would admit work that total plus holds already
 * exceeds. The observation and the per-run view must therefore describe the
 * same snapshot. A run outside a rule's window is not part of that rule's
 * total at all, so that rule imposes no requirement; keeping its hold would
 * double-count spend the next launch can never observe. */
function settlementCovered(r: Reservation, usage: VisibleRunUsage,
  observations: SpendObservations, rules: Rule[]): boolean {
  if (r.actual == null) return false;
  if (r.actual === 0) return true;
  if (r.run_id !== null && !matchesRunOwner(r, usage[r.run_id])) return false;
  const measured = measuredAmount(usage, r.run_id, r.unit);
  if (measured === null || measured !== r.actual) return false;
  const windows = r.run_id === null ? {} : (usage[r.run_id].windows ?? {});
  // A removed agent rule leaves the Goal rule, which still covers every run
  // in the Goal, including this agent's.
  const sameUnit = applicableSpendRules(rules, r.agent_id)
    .filter(rule => rule.unit === r.unit);
  if (sameUnit.length === 0) return false;
  return sameUnit.every(rule => {
    if (windows[rule.window] === false) return true;
    // A legacy run without an owner cannot replace a hold in an agent total.
    if (rule.agent_id !== null && usage[r.run_id!]?.agent_id !== rule.agent_id) return false;
    // A rule this request did not measure is vouched for by the Goal
    // observation of the same unit: it sees every run in the Goal. A caller
    // that read before the row landed is fenced by settlement_revision, and
    // a caller that read after it sees the run in its own scope total.
    const scopeObservation = observations[rule.agent_id ?? ""] ?? observations[""];
    return scopeObservation !== undefined && scopeObservation !== null
      && scopeObservation.unit === r.unit
      && scopeObservation.coverage === "complete"
      && scopeObservation.observed >= r.actual!;
  });
}

/** Settlement is the measurement commit point; a settled reservation releases
 * its hold only once its run's usage is visible in the same observation that
 * grades the next launch. Until then it keeps occupying headroom. */
function confirmSettlements(store: Store, usage: VisibleRunUsage,
  observations: SpendObservations, rules: Rule[]): void {
  let released = false;
  for (const r of store.reservations) {
    if (r.usage_visible || r.actual == null) continue;
    if (r.state !== "settled" && r.state !== "breached") continue;
    if (settlementCovered(r, usage, observations, rules)) {
      r.usage_visible = true;
      released = true;
    }
  }
  if (released) store.settlement_revision++;
}

type RuleBinding = {
  revision: number;
  window: SpendWindow;
  unit: SpendUnit;
  amount: number;
  mode: SpendMode;
};

/** Decode the policy fingerprint an observation was measured against. A caller
 * that supplies raw amounts (or an older CLI) may omit it; the lock-side
 * comparison is what closes the read-then-write window. */
function ruleBindings(value: unknown): Record<string, RuleBinding> | null {
  if (value == null) return null;
  const p = requireJsonObject(value, "rule bindings");
  const out: Record<string, RuleBinding> = {};
  for (const [key, raw] of Object.entries(p)) {
    const b = requireJsonObject(raw, "rule binding");
    const u = unit(b.unit);
    out[key] = {
      revision: nonNegative(b.revision, "rule binding revision"),
      window: windowOf(b.window),
      unit: u,
      amount: positiveAmount(b.amount, u),
      mode: mode(b.mode),
    };
  }
  return out;
}

function snapshotRuleBindings(rules: Rule[]): Record<string, RuleBinding> {
  const out: Record<string, RuleBinding> = {};
  for (const rule of rules) {
    out[rule.agent_id ?? ""] = {
      revision: rule.revision,
      window: rule.window,
      unit: rule.unit,
      amount: rule.amount,
      mode: rule.mode,
    };
  }
  return out;
}

function sameRuleBindings(
  left: Record<string, RuleBinding>,
  right: Record<string, RuleBinding>,
): boolean {
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  if (leftKeys.length !== rightKeys.length) return false;
  return leftKeys.every(key => {
    const a = left[key];
    const b = right[key];
    return b !== undefined
      && a.revision === b.revision
      && a.window === b.window
      && a.unit === b.unit
      && a.amount === b.amount
      && a.mode === b.mode;
  });
}

function assertRuleBindings(
  bindings: Record<string, RuleBinding> | null,
  rules: Rule[],
): void {
  if (bindings === null) return;
  for (const [key, b] of Object.entries(bindings)) {
    const rule = rules.find(r => (r.agent_id ?? "") === key);
    if (!rule) {
      fail("observed spend was measured against a scope with no current ceiling rule");
    }
    if (rule.revision !== b.revision || rule.window !== b.window
      || rule.unit !== b.unit || rule.amount !== b.amount || rule.mode !== b.mode) {
      fail("observed spend was measured against a different ceiling policy; re-read and retry");
    }
  }
}

function decode(value: unknown, goal: string): Store {
  const p = requireJsonObject(value, "spend ceiling store");
  if (p.schema_version !== SPEND_CEILING_SCHEMA || p.goal_id !== goal) {
    fail("spend ceiling store identity/schema mismatch");
  }
  const revision = nonNegative(p.revision, "revision");
  const settlementRevision = p.settlement_revision == null
    ? 0 : nonNegative(p.settlement_revision, "settlement_revision");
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
  if (p.reservations !== undefined && !Array.isArray(p.reservations)) {
    fail("spend ceiling reservations must be an array");
  }
  const seenRequests = new Set<string>();
  const reservations = ((p.reservations ?? []) as unknown[]).map(raw => {
    const r = requireJsonObject(raw, "reservation");
    const requestId = text(r.request_id, "request_id");
    if (seenRequests.has(requestId)) fail("duplicate reservation request_id");
    seenRequests.add(requestId);
    const agentId = r.agent_id == null ? null : text(r.agent_id, "agent_id");
    const u = unit(r.unit);
    const amount = nonNegativeSpend(r.amount, u, "reservation amount");
    const state = requireStringLiteral(r.state,
      ["reserved", "settled", "released", "breached"] as const, "reservation state");
    const launchProfile = r.launch_profile == null ? null
      : launcherProfile(r.launch_profile, "reservation launch_profile");
    if (launchProfile && launchProfile.unit !== u) {
      fail("reservation launch_profile unit does not match the reservation");
    }
    return {
      request_id: requestId,
      goal_id: goal,
      agent_id: agentId,
      unit: u,
      amount,
      state,
      // Older records predate the flag; only a positive reservation amount
      // could have come from an applied bound.
      bounded: r.bounded === undefined ? amount > 0 : requireBoolean(r.bounded, "bounded"),
      created_at: text(r.created_at, "created_at"),
      terminal_evidence: r.terminal_evidence == null ? null : text(r.terminal_evidence, "terminal_evidence"),
      actual: r.actual == null ? null : nonNegativeSpend(r.actual, u, "actual"),
      run_id: r.run_id == null ? null : text(r.run_id, "run_id"),
      // Records written before settlement visibility tracking have no flag;
      // they already released at settlement and keep that legacy behavior.
      usage_visible: r.usage_visible === undefined
        ? true : requireBoolean(r.usage_visible, "usage_visible"),
      // Older reservations predate the record; they keep the legacy replay.
      decision: r.decision == null ? null : storedDecision(r.decision, goal, agentId),
      // A record written before this field still checks unit and amount
      // below; a current record also proves the readback it was admitted with.
      launch_binding: r.launch_binding == null
        ? null : launchBound(r.launch_binding),
      launch_profile: launchProfile,
      // A reservation written before dispatch tracking may already have sent
      // its one launch, so history decodes as consumed.
      launch_dispatch: r.launch_dispatch === undefined ? "issued"
        : requireStringLiteral(r.launch_dispatch, ["pending", "issued"] as const,
          "launch_dispatch"),
      // A reservation written before this snapshot cannot prove which policy
      // it was admitted against, so begin_launch refuses it (fail closed).
      launch_policy: r.launch_policy == null
        ? null : ruleBindings(r.launch_policy),
    };
  });
  if (p.launcher_qualifications !== undefined && !Array.isArray(p.launcher_qualifications)) {
    fail("spend ceiling launcher qualifications must be an array");
  }
  const launcherQualifications = ((p.launcher_qualifications ?? []) as unknown[])
    .map(raw => qualification(raw));
  const seenLaunchers = new Set<string>();
  for (const q of launcherQualifications) {
    const k = `${q.profile_id}\u0000${q.unit}`;
    if (seenLaunchers.has(k)) fail("duplicate launcher qualification profile/unit");
    seenLaunchers.add(k);
  }
  return {schema_version: SPEND_CEILING_SCHEMA, goal_id: goal, revision, rules, reservations,
    settlement_revision: settlementRevision, launcher_qualifications: launcherQualifications};
}

async function load(path: string, goal: string): Promise<Store> {
  try {
    return decode(JSON.parse(await readFile(path, "utf8")), goal);
  } catch (e) {
    if ((e as NodeJS.ErrnoException).code !== "ENOENT") throw e;
    return {schema_version: SPEND_CEILING_SCHEMA, goal_id: goal, revision: 0, rules: [],
      reservations: [], settlement_revision: 0, launcher_qualifications: []};
  }
}

/** Headroom a reservation still consumes: the original bound while in flight,
 * and the settled actual until the run's authoritative usage is visible. */
function heldByReservation(r: Reservation): number {
  if (r.state === "reserved") return r.amount;
  return r.actual ?? r.amount;
}

function consumesHeadroom(r: Reservation): boolean {
  return r.state === "reserved"
    || ((r.state === "settled" || r.state === "breached") && !r.usage_visible);
}

function outstandingForRule(reservations: Reservation[], rule: Rule): number {
  return reservations
    .filter(r => consumesHeadroom(r) && r.unit === rule.unit
      && (rule.agent_id === null || r.agent_id === rule.agent_id))
    .reduce((sum, r) => sum + heldByReservation(r), 0);
}

export function applicableSpendRule(rules: Rule[], agentId: string | null): Rule | null {
  const exact = rules.find(r => r.agent_id !== null && r.agent_id === agentId);
  if (exact) return exact;
  return rules.find(r => r.agent_id === null) ?? null;
}

/** Every applicable rule constrains admission; an agent rule may narrow a Goal
 * rule but can never replace or weaken it. */
export function applicableSpendRules(rules: Rule[], agentId: string | null): Rule[] {
  const goal = rules.find(r => r.agent_id === null) ?? null;
  const agent = agentId === null ? null
    : rules.find(r => r.agent_id === agentId) ?? null;
  return [goal, agent].filter((r): r is Rule => r !== null);
}

export type SpendObservation = {
  unit: SpendUnit;
  observed: number;
  coverage: "complete" | "partial" | "unreadable";
};

/** One observation per rule scope: the Goal rule reads the Goal's own window
 * and unit, each Agent rule reads its own. Keyed by ``agent_id ?? ""``. */
export type SpendObservations = Record<string, SpendObservation | null>;

/** Opaque identity of the executable configuration that applies a bound. The
 * profile is stable across Turns: the prompt and Turn id differ, the launcher
 * does not. */
export type LauncherProfile = {id: string; unit: SpendUnit};

/** One launcher profile's current qualification for a unit. A breach replaces
 * the record so at most one current status exists per (profile, unit). */
export type LauncherQualification = {
  profile_id: string;
  unit: SpendUnit;
  breach: {
    reservation_id: string;
    run_id: string | null;
    bound: number;
    actual: number;
    recorded_at: string;
  };
  requalification: {
    owner_reference: string;
    evidence: string;
    requalified_at: string;
  } | null;
};

export type SpendLaunchBound = {
  unit: SpendUnit;
  amount: number;
  source: string;
  readback_id: string;
  /** An operator-declared estimate, not an applied executable bound. */
  advisory: boolean;
  /** Only an executable bound carries the launcher that applies it. */
  launcher_profile?: LauncherProfile | null;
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

/** Evaluate one rule. Every decision must admit before admission is possible. */
function evaluateRule(rule: Rule, observation: SpendObservation | null,
  launchBound: SpendLaunchBound | null, held: number, goalId: string,
  agentId: string | null): SpendDecision {
  const base: SpendDecision = {
    schema_version: SPEND_CEILING_DECISION_SCHEMA,
    goal_id: goalId,
    agent_id: agentId,
    decision: "admit",
    reason_code: "within_ceiling",
    mode: rule.mode,
    unit: rule.unit,
    window: rule.window,
    ceiling: rule.amount,
    observed: observation?.observed ?? null,
    coverage: observation?.coverage ?? "unknown",
    launch_bound: null,
    headroom_before: observation
      ? Math.max(0, rule.amount - observation.observed - held)
      : null,
    warning: null,
  };
  // A declared bound must be expressed in the same unit the rule measures,
  // whatever the mode: soft rules still hold the bound at admission, so a
  // cross-unit amount would settle against a mismatch. Surface it as a typed
  // decision instead of rejecting the whole request.
  if (launchBound && launchBound.unit !== rule.unit) {
    return {...base, decision: "deny", reason_code: "spend_launch_bound_unit_mismatch"};
  }
  const exhausted = (): SpendDecision => ({
    ...base, decision: "deny", reason_code: "spend_ceiling_exceeded", headroom_before: 0,
  });
  if (!observation || observation.coverage === "unreadable") {
    // A hard ceiling never admits on unprovable spend; only soft mode may warn.
    if (rule.mode === "soft" && rule.unknown_spend === "admit_with_warning") {
      // Missing history cannot free known reservations or pending settlements.
      if (held >= rule.amount) return exhausted();
      return {...base, warning: "spend_measurement_unreadable"};
    }
    return {...base, decision: "deny", reason_code: "spend_measurement_unreadable"};
  }
  if (observation.unit !== rule.unit) {
    return {...base, decision: "deny", reason_code: "spend_measurement_unreadable"};
  }
  if (observation.coverage === "partial") {
    if (rule.unit === "usd") {
      return {...base, decision: "deny", reason_code: "spend_price_unknown"};
    }
    // Partial coverage has no proven upper bound. Only a soft rule whose owner
    // explicitly permits unknown spend may carry the warning.
    if (rule.mode === "hard" || rule.unknown_spend !== "admit_with_warning") {
      return {...base, decision: "deny", reason_code: "spend_measurement_incomplete"};
    }
    base.warning = "spend_measurement_incomplete";
  }
  if (observation.observed + held >= rule.amount) return exhausted();
  if (rule.mode === "soft") {
    // The estimate stays advisory: soft ceilings stop the next launch but
    // cannot stop the current one, so the estimate is reported without
    // becoming a bounded hold.
    return {...base, launch_bound: launchBound?.advisory ? launchBound.amount : null};
  }
  if (!launchBound || launchBound.advisory || launchBound.unit !== rule.unit) {
    return {...base, decision: "deny", reason_code: "spend_launch_bound_unavailable"};
  }
  if (observation.observed + held + launchBound.amount > rule.amount) {
    return {...base, decision: "deny", reason_code: "spend_ceiling_exceeded"};
  }
  return {...base, launch_bound: launchBound.amount};
}

const REASON_PRECEDENCE: SpendReason[] = [
  "spend_measurement_unreadable",
  "spend_measurement_incomplete",
  "spend_price_unknown",
  "spend_launch_bound_unit_mismatch",
  "spend_launch_bound_unavailable",
  "spend_launch_bound_replay_mismatch",
  "spend_launch_already_issued",
  "spend_launch_launcher_unqualified",
  "spend_launch_policy_changed",
  "spend_reservation_terminal",
  "spend_ceiling_exceeded",
];

/** The pure admission calculation over every applicable rule. */
export function evaluateSpendDecision(input: {
  goalId: string;
  agentId: string | null;
  rules: Rule[];
  observations: SpendObservations;
  launchBound: SpendLaunchBound | null;
  reservations?: Reservation[];
}): SpendDecision {
  const rules = input.rules;
  const scopedObservation = (rule: Rule): SpendObservation | null =>
    input.observations[rule.agent_id ?? ""] ?? null;
  if (rules.length === 0) {
    const any = Object.values(input.observations)[0] ?? null;
    return {
      schema_version: SPEND_CEILING_DECISION_SCHEMA,
      goal_id: input.goalId,
      agent_id: input.agentId,
      decision: "admit",
      reason_code: "unconfigured",
      mode: null,
      unit: null,
      window: null,
      ceiling: null,
      observed: any?.observed ?? null,
      coverage: any?.coverage ?? "unknown",
      launch_bound: null,
      headroom_before: null,
      warning: null,
    };
  }
  const reservations = input.reservations ?? [];
  const decisions = rules.map(rule => evaluateRule(
    rule, scopedObservation(rule), input.launchBound, outstandingForRule(reservations, rule),
    input.goalId, input.agentId));
  const denied = decisions.filter(d => d.decision === "deny");
  if (denied.length > 0) {
    return [...denied].sort((a, b) =>
      REASON_PRECEDENCE.indexOf(a.reason_code) - REASON_PRECEDENCE.indexOf(b.reason_code))[0];
  }
  // Report the rule that actually constrains this launch: a hard rule before a
  // soft one, then the smallest remaining headroom. Ceiling size alone compares
  // rules with different windows or units as if they were the same measure.
  const rank = (d: SpendDecision) => (d.mode === "hard" ? 0 : 1);
  const headroom = (d: SpendDecision) => d.headroom_before ?? Number.POSITIVE_INFINITY;
  const tightest = [...decisions].sort((a, b) =>
    rank(a) - rank(b) || headroom(a) - headroom(b) || (a.ceiling ?? 0) - (b.ceiling ?? 0))[0];
  return {...tightest, warning: decisions.find(d => d.warning !== null)?.warning ?? null};
}

/** Decode the per-scope observations. With no configured rule there is no
 * scope to compare against, so a caller may still report what it measured. */
function observations(value: unknown, rules: Rule[]): SpendObservations {
  if (value == null) return {};
  const p = requireJsonObject(value, "observed spend");
  const units = new Map(rules.map(rule => [rule.agent_id ?? "", rule.unit] as const));
  const out: SpendObservations = {};
  for (const [key, raw] of Object.entries(p)) {
    if (rules.length > 0 && !units.has(key)) {
      fail("observed spend is keyed by an applicable scope");
    }
    out[key] = observation(raw, units.get(key) ?? null);
  }
  return out;
}

function observation(value: unknown, ruleUnit: SpendUnit | null): SpendObservation | null {
  if (value == null) return null;
  const p = requireJsonObject(value, "observed spend");
  const u = unit(p.unit);
  if (ruleUnit && u !== ruleUnit) fail("observed unit does not match the ceiling unit");
  const coverage = requireStringLiteral(p.coverage, ["complete", "partial", "unreadable"] as const,
    "observation coverage");
  const observed = nonNegativeSpend(p.observed, u, "observed spend");
  return {unit: u, observed, coverage};
}

function launchBound(value: unknown): SpendLaunchBound | null {
  if (value == null) return null;
  const p = requireJsonObject(value, "launch bound");
  const u = unit(p.unit);
  const amount = positiveAmount(p.amount, u);
  if (p.advisory != null && typeof p.advisory !== "boolean") {
    fail("launch bound advisory must be a boolean");
  }
  const advisory = p.advisory === true;
  // An executable bound must name the readback that proves the Host applied
  // it. An advisory estimate was never applied, so it carries no readback.
  let readbackId: string;
  if (p.readback_id == null || (advisory && p.readback_id === "")) {
    // `text` intentionally rejects an empty id; only an advisory estimate is
    // allowed to carry no readback, while an executable bound must fail closed.
    readbackId = advisory ? "" : text(p.readback_id, "launch bound readback_id");
  } else {
    readbackId = text(p.readback_id, "launch bound readback_id");
  }
  let profile: LauncherProfile | null = null;
  if (p.launcher_profile != null) {
    if (advisory) fail("an advisory launch bound cannot name a launcher profile");
    profile = launcherProfile(p.launcher_profile, "launch bound launcher_profile");
    if (profile.unit !== u) {
      fail("launch bound launcher profile unit does not match the bound");
    }
  }
  return {
    unit: u,
    amount,
    source: text(p.source, "launch bound source"),
    readback_id: readbackId,
    advisory,
    launcher_profile: profile,
  };
}

function scope(p: JsonObject, goal: string): {goal_id: string; agent_id: string | null} {
  const g = text(p.goal_id, "goal_id");
  if (g !== goal) fail("goal_id does not match the store goal");
  return {goal_id: g, agent_id: p.agent_id == null ? null : text(p.agent_id, "agent_id")};
}

function reservationView(r: Reservation): JsonObject {
  return {
    request_id: r.request_id, agent_id: r.agent_id, unit: r.unit, amount: r.amount,
    state: r.state, bounded: r.bounded, actual: r.actual,
    run_id: r.run_id, usage_visible: r.usage_visible,
    terminal_evidence: r.terminal_evidence, created_at: r.created_at,
    launch_dispatch: r.launch_dispatch, launch_profile: r.launch_profile,
  };
}

function replayDecision(r: Reservation): SpendDecision {
  if (r.decision) {
    // A repeated request reads back exactly what the first admission returned,
    // including a soft warning and its rule mode/window/observation.
    return {...r.decision};
  }
  const breached = r.state === "breached";
  return {
    schema_version: SPEND_CEILING_DECISION_SCHEMA,
    goal_id: r.goal_id,
    agent_id: r.agent_id,
    decision: "admit",
    reason_code: breached ? "spend_ceiling_exceeded" : "within_ceiling",
    mode: null,
    unit: r.unit,
    window: null,
    ceiling: null,
    observed: r.actual,
    coverage: "replay",
    // Only an applied bound is a bound; a soft admission carries a placeholder.
    launch_bound: r.bounded ? r.amount : null,
    headroom_before: null,
    warning: breached && r.bounded ? "settled_above_bound" : null,
  };
}

/** Tell whether a replay would launch under a different binding than the one
 * the first admission reserved. A soft pair keeps the legacy replay; a hard
 * launch must repeat the same unit, amount and the readback it was admitted
 * with. */
function replayLaunchMismatch(replay: Reservation,
  requested: SpendLaunchBound | null): boolean {
  const requestedBounded = requested !== null && !requested.advisory;
  if (!replay.bounded && !requestedBounded) return false;
  if (replay.bounded !== requestedBounded) return true;
  if (!replay.bounded) return true;
  if (!requested) return true;
  if (requested.unit !== replay.unit || requested.amount !== replay.amount) return true;
  const stored = replay.launch_binding;
  // A reservation written before the field still checks the amount above.
  if (stored && (requested.unit !== stored.unit || requested.amount !== stored.amount
    || requested.readback_id !== stored.readback_id)) return true;
  if (stored) {
    const requestedProfile = requested.launcher_profile ?? null;
    const storedProfile = stored.launcher_profile ?? null;
    if ((requestedProfile === null) !== (storedProfile === null)) return true;
    if (requestedProfile && storedProfile
      && requestedProfile.id !== storedProfile.id) return true;
  }
  return false;
}

/** A replay that restates a larger budget is denied, keeping the first hold. */
function replayMismatchDecision(replay: Reservation): SpendDecision {
  return {...replayDecision(replay), decision: "deny",
    reason_code: "spend_launch_bound_replay_mismatch", warning: null};
}

/** A replay of a settled, released or breached hold reads back the first
 * receipt but grants no permission to launch a second time. */
function replayTerminalDecision(replay: Reservation): SpendDecision {
  return {...replayDecision(replay), decision: "deny",
    reason_code: "spend_reservation_terminal", warning: null};
}

const ruleView = (rule: Rule): JsonObject => ({
  unit: rule.unit, mode: rule.mode, window: rule.window, amount: rule.amount,
  unknown_spend: rule.unknown_spend, revision: rule.revision,
  owner_reference: rule.owner_reference, agent_id: rule.agent_id,
});

function projection(store: Store, s: {goal_id: string; agent_id: string | null}): JsonObject {
  const rules = applicableSpendRules(store.rules, s.agent_id);
  const rule = [...rules].sort((a, b) => (a.unit === b.unit ? a.amount - b.amount : 0))[0]
    ?? null;
  return {
    schema_version: SPEND_CEILING_RESULT_SCHEMA,
    goal_id: store.goal_id,
    agent_id: s.agent_id,
    configuration_revision: store.revision,
    settlement_revision: store.settlement_revision,
    configured: rules.length > 0,
    rule: rule ? ruleView(rule) : null,
    contributing_rules: rules.map(ruleView),
    // Nothing here stops a launch by itself: a caller must consult the preview
    // or hold a reservation. Managed Turn admission is a separate integration.
    enforcement: rules.length ? "manual_admission" : "preview_only",
    // A Goal read must show every reservation that consumes the Goal ceiling,
    // including the ones held through an agent rule.
    outstanding_reserved: store.reservations
      .filter(r => consumesHeadroom(r)
        && (r.agent_id === null || s.agent_id === null || r.agent_id === s.agent_id))
      .map(reservationView),
    unqualified_launchers: store.launcher_qualifications
      .filter(q => q.requalification === null)
      .map(qualificationView),
  };
}

/** Read, configure (exact-revision CAS), preview, admit or settle. */
export async function manageSpendCeiling(p: JsonObject): Promise<JsonObject> {
  const operation = requireStringLiteral(p.operation,
    ["read", "configure", "preview", "admit", "settle", "release",
      "begin_launch", "requalify_launcher"] as const, "operation");
  const goal = text(p.goal_id, "goal_id");
  const root = requireNonEmptyString(p.runtime_root, "runtime_root");
  const s = scope(p, goal);
  const path = spendCeilingStorePath(root, goal);
  const act = async (): Promise<JsonObject> => {
    const store = await load(path, goal);
    if (operation === "read") return projection(store, s);
    if (operation === "requalify_launcher") {
      if (s.agent_id !== null) {
        fail("requalification is a Goal-scoped owner operation; omit agent_id");
      }
      const profile = launcherProfile(p.launcher_profile, "launcher_profile");
      const ownerReference = text(p.owner_reference, "owner_reference");
      const evidence = text(p.requalification_evidence, "requalification_evidence");
      const record = store.launcher_qualifications.find(q =>
        q.profile_id === profile.id && q.unit === profile.unit);
      if (!record || record.requalification !== null) {
        fail("no launcher disqualification is waiting for this profile and unit");
      }
      record.requalification = {
        owner_reference: ownerReference,
        evidence,
        requalified_at: new Date().toISOString(),
      };
      await atomicWriteJson(path, store);
      return {...projection(store, s), requalified: qualificationView(record)};
    }
    let requestId: string | null = null;
    if (operation === "admit") {
      requestId = text(p.request_id, "request_id");
      const replay = store.reservations.find(r => r.request_id === requestId);
      if (replay) {
        if (replay.goal_id !== goal || replay.agent_id !== s.agent_id) {
          conflict("request_id already belongs to a different scope");
        }
        // The first admission's binding is the one the hold was graded
        // against; a replay repeating the request_id with another budget
        // must not hand the Host a larger launch than the reservation covers.
        if (replayLaunchMismatch(replay, launchBound(p.launch_bound))) {
          return {...projection(store, s), decision: replayMismatchDecision(replay),
            replay: true, reservation: reservationView(replay)};
        }
        // A replay is idempotent only while the hold is still reserved. A
        // settled, released or breached receipt is history: read it back, but
        // never send another launch under a hold that no longer exists.
        if (replay.state !== "reserved") {
          return {...projection(store, s), decision: replayTerminalDecision(replay),
            replay: true, reservation: reservationView(replay)};
        }
        return {...projection(store, s), decision: replayDecision(replay),
          replay: true, reservation: reservationView(replay)};
      }
    }
    const current = applicableSpendRule(store.rules, s.agent_id);
    const existing = store.rules.find(r => r.agent_id === s.agent_id) ?? null;
    if (operation === "preview" || operation === "admit") {
      const rules = applicableSpendRules(store.rules, s.agent_id);
      // The CLI observes usage before this writes the reservation. A policy
      // change in that gap must not grade old usage against the new window.
      assertRuleBindings(ruleBindings(p.rule_bindings), rules);
      const expectedSettlementRevision = p.expected_settlement_revision == null
        ? null : nonNegative(p.expected_settlement_revision, "expected_settlement_revision");
      if (expectedSettlementRevision !== null
        && expectedSettlementRevision !== store.settlement_revision) {
        // A release by another request frees a hold this observation may not
        // count. Reject rather than grade stale usage against newer holds.
        fail("observed spend was measured against an older settlement state; re-read and retry");
      }
      const observed = observations(p.observations, rules);
      confirmSettlements(store, visibleRunUsage(p.visible_run_usage), observed, store.rules);
      const bound = launchBound(p.launch_bound);
      const decision = launcherGate(store, rules, bound, evaluateSpendDecision({
        goalId: goal, agentId: s.agent_id, rules,
        observations: observed, launchBound: bound,
        reservations: store.reservations,
      }));
      if (operation === "preview") return {...projection(store, s), decision};
      if (rules.length === 0) return {...projection(store, s), decision};
      if (decision.decision !== "admit") return {...projection(store, s), decision};
      // Hold the bound against the unit it was measured in; a soft admission
      // reserves a placeholder with nothing to breach.
      const heldUnit = bound ? bound.unit : rules[0].unit;
      const bounded = bound !== null && !bound.advisory;
      const reservation: Reservation = {
        request_id: requestId as string, goal_id: goal, agent_id: s.agent_id,
        unit: heldUnit, amount: bounded ? bound.amount : 0,
        bounded, state: "reserved",
        created_at: new Date().toISOString(), terminal_evidence: null, actual: null,
        run_id: null, usage_visible: false,
        decision,
        launch_binding: bounded && bound ? {...bound, advisory: false} : null,
        launch_profile: bounded && bound ? (bound.launcher_profile ?? null) : null,
        launch_dispatch: "pending",
        launch_policy: snapshotRuleBindings(rules),
      };
      store.reservations = [...store.reservations, reservation];
      await atomicWriteJson(path, store);
      return {...projection(store, s), decision, reservation: reservationView(reservation)};
    }
    if (operation === "begin_launch") {
      const heldId = text(p.request_id, "request_id");
      const reservation = store.reservations.find(r => r.request_id === heldId);
      if (!reservation) fail("reservation not found for request_id");
      if (reservation.goal_id !== goal || reservation.agent_id !== s.agent_id) {
        conflict("request_id belongs to a different scope");
      }
      if (reservation.state !== "reserved") {
        return {...projection(store, s), launch_allowed: false,
          reason_code: "spend_reservation_terminal",
          reservation: reservationView(reservation)};
      }
      if (reservation.launch_dispatch !== "pending") {
        // The hold may already have sent a launch whose readback never
        // arrived. Refusing here keeps the one-launch-per-hold invariant.
        return {...projection(store, s), launch_allowed: false,
          reason_code: "spend_launch_already_issued",
          reservation: reservationView(reservation)};
      }
      const currentPolicy = snapshotRuleBindings(
        applicableSpendRules(store.rules, reservation.agent_id));
      if (reservation.launch_policy === null
        || Object.keys(reservation.launch_policy).length === 0
        || !sameRuleBindings(reservation.launch_policy, currentPolicy)) {
        // A replay keeps the original admission receipt, but the policy that
        // admission was graded against no longer holds. Especially, a soft
        // admission made while rules were soft must not launch after they
        // become hard with no executable bound. The caller must re-admit.
        return {...projection(store, s), launch_allowed: false,
          reason_code: "spend_launch_policy_changed",
          reservation: reservationView(reservation)};
      }
      const currentHardRules = applicableSpendRules(store.rules, reservation.agent_id)
        .filter(r => r.mode === "hard" && r.unit === reservation.unit);
      if (reservation.bounded && currentHardRules.length > 0
        && launcherBlocked(store, reservation.unit, reservation.launch_profile)) {
        return {...projection(store, s), launch_allowed: false,
          reason_code: "spend_launch_launcher_unqualified",
          reservation: reservationView(reservation)};
      }
      reservation.launch_dispatch = "issued";
      await atomicWriteJson(path, store);
      return {...projection(store, s), launch_allowed: true,
        reservation: reservationView(reservation)};
    }
    if (operation === "settle" || operation === "release") {
      const requestId = text(p.request_id, "request_id");
      const reservation = store.reservations.find(r => r.request_id === requestId);
      if (!reservation) fail("reservation not found for request_id");
      if (reservation.goal_id !== goal || reservation.agent_id !== s.agent_id) {
        conflict("request_id belongs to a different scope");
      }
      const evidence = text(p.terminal_evidence, "terminal_evidence");
      const settlement = operation === "settle" ? {
        runId: text(p.run_id, "run_id"),
        actual: nonNegativeSpend(p.actual_amount, reservation.unit, "actual_amount"),
      } : null;
      const receipt = () => ({
        ...projection(store, s), reservation: reservationView(reservation),
        ...(reservation.state === "breached" ? {reason_code: "spend_reservation_breach"} : {}),
      });
      if (reservation.state !== "reserved") {
        const matches = settlement
          ? reservation.state !== "released" && reservation.run_id === settlement.runId
            && reservation.actual === settlement.actual
          : reservation.state === "released";
        if (!matches) conflict("request_id conflicts with the recorded reservation outcome");
        return {...receipt(), replayed: true};
      }
      reservation.terminal_evidence = evidence;
      if (!settlement) {
        reservation.state = "released";
      } else {
        // The hold survives until this run's row is visible in the measured index.
        const {runId, actual} = settlement;
        const usage = visibleRunUsage(p.visible_run_usage);
        const settleObservations = observations(p.observations,
          applicableSpendRules(store.rules, s.agent_id));
        if (!matchesRunOwner(reservation, usage[runId])) {
          fail("settled run belongs to a different agent");
        }
        const measured = measuredAmount(usage, runId, reservation.unit);
        if (measured !== null && measured !== actual) {
          fail("settled actual_amount does not match the run's measured usage");
        }
        const wasVisible = reservation.usage_visible;
        reservation.run_id = runId;
        reservation.actual = actual;
        reservation.usage_visible = settlementCovered(
          reservation, usage, settleObservations, store.rules);
        reservation.state = reservation.bounded && actual > reservation.amount
          ? "breached" : "settled";
        if (reservation.usage_visible && !wasVisible) store.settlement_revision++;
        confirmSettlements(store, usage, settleObservations, store.rules);
        if (reservation.state === "breached") recordLauncherBreach(store, reservation);
      }
      await atomicWriteJson(path, store);
      return receipt();
    }
    const expected = nonNegative(p.expected_revision, "expected_revision");
    if (expected !== store.revision) {
      conflict("configuration revision conflict; read current policy before changing it");
    }
    if (p.remove === true) {
      const agentRules = store.rules.filter(r => r.agent_id !== null);
      if (s.agent_id === null && agentRules.length > 0 && p.approve_reduction !== true) {
        fail("removing the Goal ceiling with agent ceilings in place requires owner-approved reduction");
      }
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
    const goalRule = store.rules.find(r => r.agent_id === null) ?? null;
    if (s.agent_id !== null && goalRule) {
      // Owner approval lowers the rule it names. It never licenses an agent
      // rule to sit above its parent ceiling.
      const looser = goalRule.unit === u && goalRule.mode === "hard" && m === "soft";
      const larger = goalRule.unit === u && amount > goalRule.amount;
      if (looser || larger) fail("an agent rule cannot weaken the Goal ceiling");
    }
    if (s.agent_id === null) {
      const narrowed = store.rules.some(r => r.agent_id !== null && r.unit === u
        && ((r.mode === "hard" && m === "soft") || r.amount > amount));
      if (narrowed && p.approve_reduction !== true) {
        fail("a Goal ceiling cannot be weakened below an agent ceiling without owner-approved reduction");
      }
    }
    const rule: Rule = {...s, unit: u, mode: m, window: w, amount,
      unknown_spend: unknown, revision: store.revision + 1, owner_reference: reference};
    store.rules = [...store.rules.filter(r => r.agent_id !== s.agent_id), rule];
    store.revision++;
    if (p.execute === true) await atomicWriteJson(path, store);
    return {...projection(store, s), written: p.execute === true, preview: p.execute !== true};
  };
  const mutating = (operation === "configure" && p.execute === true)
    || operation === "admit" || operation === "settle" || operation === "release"
    // A launch permit is handed out under the same store lock as the hold it
    // consumes; two racers must never both observe the same `pending` record.
    || operation === "begin_launch"
    || operation === "requalify_launcher";
  return mutating ? withFileMutationLock(path, act) : act();
}

export const __test = {decode, evaluateSpendDecision};
