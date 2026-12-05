/**
 * Browser-safe OAR observability, branding, and runtime configuration form
 * adapter for LoopX Dashboard.
 *
 * Imports ONLY browser-safe `@botiverse/oar` subpaths (`@botiverse/oar/observe`,
 * `@botiverse/oar/brands`, `@botiverse/oar/forms`) with zero Node built-ins.
 */
import type { RawEvent, TurnOutcome } from "@botiverse/oar/browser";
import {
  runtimeBrandIcon,
  runtimeBrands,
  type RuntimeBrand,
} from "@botiverse/oar/brands";
import {
  configForms,
  type RuntimeConfigForm,
} from "@botiverse/oar/forms";
import {
  classifyTool,
  contextUsageOf,
  failureAdvice,
  failureText,
  groupToolActivity,
  initialConversation,
  initialSessionView,
  initialTaskState,
  noticeText,
  noticeTone,
  observeStalls,
  phaseLabel,
  reduceConversation,
  reduceSessionView,
  reduceTaskState,
  statusOf,
  taskStatusLabel,
  toolActionLabel,
  toolGroupSummary,
  usageOf,
  type AgentStatus,
  type ConversationState,
  type FailureAdvice,
  type SessionView,
  type StallInfo,
  type TaskState,
} from "@botiverse/oar/observe";

export type OarThemeMode = "light" | "dark";

export interface OarRuntimeBrandSummary {
  readonly id: string;
  readonly name: string;
  readonly icon: string | null;
}

export interface OarReducedSessionSnapshot {
  readonly view: SessionView;
  readonly conversation: ConversationState;
  readonly tasks: TaskState;
  readonly status: AgentStatus;
  readonly phaseText: string;
  readonly usage: ReturnType<typeof usageOf>["value"];
  readonly contextUsage: ReturnType<typeof contextUsageOf>["value"];
}

const RUNTIME_BRAND_ALIASES: Readonly<Record<string, keyof typeof runtimeBrands>> = {
  codex: "codex",
  "codex-cli": "codex",
  codex_cli: "codex",
  claude: "claude",
  "claude-code": "claude",
  claude_code: "claude",
  dsh: "dsh",
  "deepseek-harness": "dsh",
  deepseek_harness: "dsh",
  deepseek_harness_segment: "dsh",
  pi: "pi",
  "pi-cli": "pi",
  "pi-durable": "pi-durable",
  pi_durable: "pi-durable",
  opencode: "opencode",
  opencode2: "opencode",
  antigravity: "antigravity",
  "antigravity-cli": "antigravity",
  "agy-cli": "antigravity",
  agy: "antigravity",
  kimi: "kimi",
  "kimi-cli": "kimi",
  qwen: "qwen",
  devin: "devin",
  factory: "factory",
  droid: "factory",
  grok: "grok",
  codebuddy: "codebuddy",
  qoder: "qoder",
  qodercli: "qoder",
  cursor: "cursor",
  "cursor-cli": "cursor",
  bottega: "bottega",
};

/** Normalize a LoopX agent_id or adapter alias onto its canonical OAR brand key. */
export function canonicalOarBrandId(rawId: string): keyof typeof runtimeBrands | null {
  const token = rawId.trim().toLowerCase();
  return RUNTIME_BRAND_ALIASES[token] ?? null;
}

/** Resolve offline SVG brand icon + display label for any OAR runtime or alias. */
export function resolveOarRuntimeBrand(
  runtimeOrAgentId: string,
  theme: OarThemeMode = "light",
): OarRuntimeBrandSummary | null {
  const canonical = canonicalOarBrandId(runtimeOrAgentId);
  if (!canonical) return null;
  const brand = runtimeBrands[canonical] as RuntimeBrand;
  return {
    id: canonical,
    name: brand.name,
    icon: runtimeBrandIcon(brand, theme),
  };
}

/** Return all 16 OAR built-in runtime brands resolved for the active theme. */
export function listOarRuntimeBrands(theme: OarThemeMode = "light"): readonly OarRuntimeBrandSummary[] {
  return (Object.keys(runtimeBrands) as (keyof typeof runtimeBrands)[]).map((id) => {
    const brand = runtimeBrands[id] as RuntimeBrand;
    return {
      id,
      name: brand.name,
      icon: runtimeBrandIcon(brand, theme),
    };
  });
}

/** Look up OAR's declarative configuration form schema for a runtime ID or alias. */
export function getOarRuntimeConfigForm(runtimeOrAgentId: string): RuntimeConfigForm | null {
  const canonical = canonicalOarBrandId(runtimeOrAgentId);
  if (!canonical) return null;
  return configForms[canonical] ?? null;
}

/** Return all declared OAR runtime configuration forms indexed by runtime ID. */
export function listOarRuntimeConfigForms(): Readonly<Record<string, RuntimeConfigForm>> {
  return configForms;
}

/**
 * Pure fold from OAR `RawEvent[]` records into Dashboard-ready session view,
 * conversation transcript, task state, agent status, and usage projections.
 */
export function reduceOarRecordsToView(
  sessionId: string,
  records: readonly RawEvent[],
  runtimeId?: string,
): OarReducedSessionSnapshot {
  let view = initialSessionView(sessionId);
  let conversation = initialConversation();
  let tasks = initialTaskState();
  for (const record of records) {
    view = reduceSessionView(view, record, sessionId);
    conversation = reduceConversation(conversation, record, sessionId);
    tasks = reduceTaskState(tasks, record);
  }
  const status = statusOf(records, sessionId).value;
  const phase = status.kind === "running" ? phaseLabel(status.phase, runtimeId) : status.kind;
  return {
    view,
    conversation,
    tasks,
    status,
    phaseText: phase,
    usage: usageOf(records, sessionId).value,
    contextUsage: contextUsageOf(records, sessionId).value,
  };
}

/** Format a failed OAR `TurnOutcome` into user-safe message + typed recovery advice. */
export function formatOarTurnFailure(
  outcome: Extract<TurnOutcome, { readonly kind: "failed" }>,
  runtimeName = "Agent",
): {
  readonly text: string;
  readonly advice: FailureAdvice;
} {
  const credential = "credential" in outcome ? outcome.credential : undefined;
  return {
    text: failureText(outcome.failure, runtimeName, credential),
    advice: failureAdvice(outcome.failure),
  };
}

export {
  classifyTool,
  groupToolActivity,
  noticeText,
  noticeTone,
  observeStalls,
  phaseLabel,
  taskStatusLabel,
  toolActionLabel,
  toolGroupSummary,
  type StallInfo,
};
