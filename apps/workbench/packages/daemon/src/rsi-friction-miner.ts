/**
 * Opt-in, manual-only local RSI trajectory friction adapter over the scoped
 * WorkerSessionRetrieval contract (RFC #12630 Slice 3, aligned with #12679).
 *
 * Invariants:
 * - Lives outside LoopX Core; off by default; manual invocation only (no background timer).
 * - Binds caller, Goal, work unit, and allowlisted sources before locate/read; denies missing
 *   bindings, cross-Goal scopes, unallowlisted providers, and unverified bindings fail-closed.
 * - Never reads raw session JSONL logs or falls back when retrieval is disabled/unavailable.
 * - Strips private reasoning markers and redacts paths/secrets BEFORE invoking the classifier.
 * - Denied or aborted reads deliver zero characters (0 calls) to the classifier.
 */
import { createHash } from 'node:crypto';
import {
  redactRetrievalText,
  SESSION_SOURCE_CLASSES,
  type SessionSourceClass,
  type WorkerSessionBindingDescriptor,
  type WorkerSessionRetrievalResponse,
} from './worker-session-retrieval.js';

export const RSI_MINER_RESULT_SCHEMA = 'rsi_scoped_friction_mine_v0' as const;
export const RSI_REFLECT_REPORT_SCHEMA = 'rsi_seven_day_reflect_v0' as const;

export const RSI_FRICTION_CATEGORIES = [
  'status_polling',
  'runtime_version_check',
  'manual_handoff_relay',
  'ui_or_transport_error',
] as const;
export type RsiFrictionCategory = (typeof RSI_FRICTION_CATEGORIES)[number];

export type RsiTurnClassification =
  | { kind: 'owner_decision' }
  | { kind: 'routine_progress' }
  | { kind: 'compensatory_friction'; category: RsiFrictionCategory };

export type RsiTurnClassifier = (input: {
  turn_id: string;
  event_kind: string;
  sanitized_summary: string;
  has_error: boolean;
}) => RsiTurnClassification;

export interface RsiMinerBinding {
  caller_agent_id: string;
  goal_id: string;
  unit_scope_id: string;
  work_unit_id: string;
  work_unit_kind: 'todo' | 'request';
  allowlisted_providers: readonly string[];
  allowlisted_source_classes?: readonly SessionSourceClass[];
}

export interface RsiMinerBudget {
  max_provider_calls: number;
  max_classified_chars: number;
  max_latency_ms: number;
}

export interface RsiRedactedObservation {
  source_kind: 'trajectory_friction';
  category: RsiFrictionCategory;
  fingerprint: string;
  observed_window: string;
  frequency_count: number;
  sample_denominator: {
    human_or_turn_samples: number;
    compensatory_turns: number;
    decision_turns: number;
  };
  redacted_evidence: string[];
  target_layer: 'root_cause_fix' | 'product_capability' | 'automated_check' | 'lesson_or_rule';
}

export interface RsiSuggestionCandidate {
  proposal_id: string;
  fingerprint: string;
  source_kind: 'trajectory_friction';
  evidence_level: 'observed';
  frequency_count: number;
  sample_human_turns: number;
  title: string;
  problem_summary: string;
  root_cause: string;
  proposed_solution: string;
  target_layer: 'root_cause_fix' | 'product_capability' | 'automated_check' | 'lesson_or_rule';
  draft: {
    kind: 'workflow_change' | 'artifact_draft';
    affected_artifacts: string[];
    verification_plan: string;
    falsification_criterion: string;
  };
}

export interface RsiCostReceipt {
  declared_budget: RsiMinerBudget;
  measured: {
    provider_calls: number;
    classified_chars: number;
    classifier_invocations: number;
    latency_ms: number;
    within_budget: boolean;
  };
}

export interface RsiMineResult {
  schema_version: typeof RSI_MINER_RESULT_SCHEMA;
  ok: boolean;
  status: 'completed' | 'disabled' | 'denied' | 'budget_exceeded';
  reason_code:
    | 'ok'
    | 'opt_in_required'
    | 'missing_binding'
    | 'cross_goal_denied'
    | 'unallowlisted_source'
    | 'retrieval_denied'
    | 'unverified_binding_denied'
    | 'budget_exceeded';
  advisory_only: true;
  scheduling_authorized: false;
  raw_log_fallback_used: false;
  observations: RsiRedactedObservation[];
  proposal_candidates: RsiSuggestionCandidate[];
  cost_receipt: RsiCostReceipt;
}

const SAFE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$/;
const PRIVATE_REASONING_BLOCK_RE =
  /<\s*(?:thinking|thought|reasoning|antml:thinking)\b[^>]*>[\s\S]*?<\s*\/\s*(?:thinking|thought|reasoning|antml:thinking)\s*>|(?:\breasoning\.delta\b|\binternal_reasoning\s*:)[^\n]*/gi;
const EXTRA_LOCAL_PATH_RE =
  /(?:^|[\s"'`(])(?:\/(?:Users|home|data\d*|private|var\/folders|tmp)\/[^\s"'`),;:]*|file:\/\/[^\s"'`),;:]*|[A-Za-z]:\\[^\s"'`),;:]*)/gi;

const DEFAULT_BUDGET: RsiMinerBudget = {
  max_provider_calls: 12,
  max_classified_chars: 16_000,
  max_latency_ms: 5_000,
};

export function sanitizeForRsiClassifier(raw: string): string {
  const withoutReasoning = raw
    .replace(PRIVATE_REASONING_BLOCK_RE, ' ')
    .replace(/<\s*\/?\s*(?:thinking|thought|reasoning)\b[^>]*>/gi, ' ');
  const { text } = redactRetrievalText(withoutReasoning, 420);
  return text
    .replace(EXTRA_LOCAL_PATH_RE, ' [REDACTED_PATH]')
    .replace(/\s+/g, ' ')
    .trim();
}

export const defaultRsiTurnClassifier: RsiTurnClassifier = ({ sanitized_summary, has_error }) => {
  const lower = sanitized_summary.toLowerCase();
  if (
    /\b(?:approve|approved|adopt|defer|dismiss|reject|option\s+[abc]|choose|selected|decision)\b/.test(lower) ||
    /(?:拍板|选方案|采用方案|同意|暂缓|忽略)/.test(sanitized_summary)
  ) {
    return { kind: 'owner_decision' };
  }
  if (
    /\b(?:which version|runtime revision|restarted\??|commit deployed|running build)\b/.test(lower) ||
    /(?:合入了吗|重启了吗|运行版本|跑的是哪一版)/.test(sanitized_summary)
  ) {
    return { kind: 'compensatory_friction', category: 'runtime_version_check' };
  }
  if (
    /\b(?:still running\??|progress\??|status check|any update\??|merged yet\??)\b/.test(lower) ||
    /(?:进度呢|还在跑吗|现在还有哪些\s*pr|什么时候可以合入)/.test(sanitized_summary)
  ) {
    return { kind: 'compensatory_friction', category: 'status_polling' };
  }
  if (
    /\b(?:check pr comments|relay review|manual handoff|fix review comment)\b/.test(lower) ||
    /(?:看看\s*pr\s*评论|手动传话|去改一下评论)/.test(sanitized_summary)
  ) {
    return { kind: 'compensatory_friction', category: 'manual_handoff_relay' };
  }
  if (
    has_error ||
    /\b(?:stuck sending|timeout|error|failed|overflow|clipped)\b/.test(lower) ||
    /(?:报错|发不出去|正在发送|太挤了|看不懂)/.test(sanitized_summary)
  ) {
    return { kind: 'compensatory_friction', category: 'ui_or_transport_error' };
  }
  return { kind: 'routine_progress' };
};

const CATEGORY_CATALOG: Record<
  RsiFrictionCategory,
  {
    title: string;
    root_cause: string;
    proposed_solution: string;
    target_layer: RsiSuggestionCandidate['target_layer'];
    affected_artifacts: string[];
    verification_plan: string;
  }
> = {
  status_polling: {
    title: 'Surface live PR & turn progress changes in Goal overview without chat polling',
    root_cause: 'Operators poll status in chat when Goal overview lacks compact delta and merge-readiness state.',
    proposed_solution: 'Project verified PR readiness and turn deltas directly in the Goal status surface.',
    target_layer: 'product_capability',
    affected_artifacts: ['apps/workbench/packages/daemon/src/product-loops.ts'],
    verification_plan: 'Verify Goal surface renders PR readiness and turn delta across 390px and 1440px.',
  },
  runtime_version_check: {
    title: 'Expose frozen startup revision in Diagnostics to eliminate version-check turns',
    root_cause: 'Running daemon revision was not visible in Diagnostics after merges or branch switches.',
    proposed_solution: 'Display frozen startup git SHA and dirty state in Workbench Diagnostics.',
    target_layer: 'product_capability',
    affected_artifacts: ['apps/workbench/packages/daemon/src/diagnostics.ts'],
    verification_plan: 'Verify Diagnostics reports immutable startup revision matching /api/health.',
  },
  manual_handoff_relay: {
    title: 'Automate Author-Reviewer PR feedback polling via bounded continuous_monitor Todo',
    root_cause: 'Manual copy-paste of PR review comments across sessions consumes human turns.',
    proposed_solution: 'Use canonical continuous_monitor PR watch Todo to surface actionable review deltas.',
    target_layer: 'automated_check',
    affected_artifacts: ['loopx/capabilities/pr_review_queue/core.py'],
    verification_plan: 'Verify monitor Todo detects new review threads without duplicate quota spend.',
  },
  ui_or_transport_error: {
    title: 'Decouple chat ingress acknowledgement from background turn startup and surface clear errors',
    root_cause: 'Synchronous startup waits and uncaught UI transport errors stall interactive turns.',
    proposed_solution: 'Persist queued ingress receipt immediately and isolate background turn startup.',
    target_layer: 'root_cause_fix',
    affected_artifacts: ['loopx/chat/server.py'],
    verification_plan: 'Verify message ingress returns durable receipt promptly while turn starts asynchronously.',
  },
};

function validateBinding(binding: RsiMinerBinding): RsiMineResult['reason_code'] | null {
  if (
    !SAFE_ID_RE.test(binding.caller_agent_id || '') ||
    !SAFE_ID_RE.test(binding.goal_id || '') ||
    !SAFE_ID_RE.test(binding.work_unit_id || '') ||
    (binding.work_unit_kind !== 'todo' && binding.work_unit_kind !== 'request') ||
    !Array.isArray(binding.allowlisted_providers) ||
    binding.allowlisted_providers.length === 0 ||
    binding.allowlisted_providers.some((p) => !SAFE_ID_RE.test(p || ''))
  ) {
    return 'missing_binding';
  }
  const unit = (binding.unit_scope_id || '').trim();
  if (!unit) return 'missing_binding';
  if (unit !== `goal:${binding.goal_id}` && !unit.startsWith(`goal:${binding.goal_id}:`)) {
    return 'cross_goal_denied';
  }
  return null;
}

export function runManualScopedRsiMiner(options: {
  optIn: boolean;
  binding: RsiMinerBinding;
  observedWindow: string;
  retrieve: (params: Record<string, unknown>) => WorkerSessionRetrievalResponse;
  classifier?: RsiTurnClassifier;
  budget?: Partial<RsiMinerBudget>;
  clockMs?: () => number;
}): RsiMineResult {
  const clock = options.clockMs ?? (() => Date.now());
  const startedAt = clock();
  const budget: RsiMinerBudget = {
    max_provider_calls: options.budget?.max_provider_calls ?? DEFAULT_BUDGET.max_provider_calls,
    max_classified_chars: options.budget?.max_classified_chars ?? DEFAULT_BUDGET.max_classified_chars,
    max_latency_ms: options.budget?.max_latency_ms ?? DEFAULT_BUDGET.max_latency_ms,
  };
  let providerCalls = 0;
  let classifiedChars = 0;
  let classifierInvocations = 0;

  const abort = (
    status: RsiMineResult['status'],
    reason_code: RsiMineResult['reason_code'],
  ): RsiMineResult => ({
    schema_version: RSI_MINER_RESULT_SCHEMA,
    ok: false,
    status,
    reason_code,
    advisory_only: true,
    scheduling_authorized: false,
    raw_log_fallback_used: false,
    observations: [],
    proposal_candidates: [],
    cost_receipt: {
      declared_budget: budget,
      measured: {
        provider_calls: providerCalls,
        classified_chars: classifiedChars,
        classifier_invocations: classifierInvocations,
        latency_ms: Math.max(0, clock() - startedAt),
        within_budget:
          providerCalls <= budget.max_provider_calls &&
          classifiedChars <= budget.max_classified_chars &&
          clock() - startedAt <= budget.max_latency_ms,
      },
    },
  });

  if (options.optIn !== true) return abort('disabled', 'opt_in_required');
  const bindingErr = validateBinding(options.binding);
  if (bindingErr) return abort('denied', bindingErr);
  if (budget.max_provider_calls < 2 || budget.max_classified_chars <= 0) {
    return abort('budget_exceeded', 'budget_exceeded');
  }

  const { binding } = options;
  const allowProviders = new Set(binding.allowlisted_providers);
  const allowSources = new Set<SessionSourceClass>(
    binding.allowlisted_source_classes?.length ? binding.allowlisted_source_classes : SESSION_SOURCE_CLASSES,
  );
  const workFilter =
    binding.work_unit_kind === 'todo' ? { todoId: binding.work_unit_id } : { requestId: binding.work_unit_id };

  // Step 1: Scoped locate before reading any session content.
  providerCalls += 1;
  const located = options.retrieve({
    operation: 'locate',
    scope: 'workers',
    goalId: binding.goal_id,
    ...workFilter,
    execute: true,
  });
  const locReceipt = located.receipt;
  if (locReceipt.goal_id && locReceipt.goal_id !== binding.goal_id) return abort('denied', 'cross_goal_denied');
  if (locReceipt.unit_scope_id && !locReceipt.unit_scope_id.startsWith(`goal:${binding.goal_id}`)) {
    return abort('denied', 'cross_goal_denied');
  }
  if (!locReceipt.ok || locReceipt.status !== 'completed') return abort('denied', 'retrieval_denied');
  if (!allowProviders.has(locReceipt.provider_id) || !allowSources.has(locReceipt.source_class)) {
    return abort('denied', 'unallowlisted_source');
  }

  const verifiedBindings = (located.context.bindings ?? []).filter(
    (b): b is WorkerSessionBindingDescriptor & { binding_ref: string } =>
      typeof b.binding_ref === 'string' && b.binding_ref.length > 0 && typeof b.session_ref === 'string' && b.session_ref.length > 0,
  );
  if (verifiedBindings.length === 0) return abort('denied', 'unverified_binding_denied');

  // Step 2: Pull bounded timelines ONLY for verified bindings, enforcing budget BEFORE classifying.
  const classify = options.classifier ?? defaultRsiTurnClassifier;
  const stagedItems: Array<{ turn_id: string; event_kind: string; sanitized_summary: string; has_error: boolean }> = [];

  for (const vb of verifiedBindings) {
    if (providerCalls + 1 > budget.max_provider_calls || clock() - startedAt > budget.max_latency_ms) {
      return abort('budget_exceeded', 'budget_exceeded');
    }
    providerCalls += 1;
    const tl = options.retrieve({
      operation: 'timeline',
      scope: 'workers',
      goalId: binding.goal_id,
      ...workFilter,
      bindingRef: vb.binding_ref,
      sessionRef: vb.session_ref,
      limit: 20,
      execute: true,
    });
    if (tl.receipt.goal_id && tl.receipt.goal_id !== binding.goal_id) return abort('denied', 'cross_goal_denied');
    if (!tl.receipt.ok || tl.receipt.status !== 'completed') return abort('denied', 'retrieval_denied');
    if (!allowProviders.has(tl.receipt.provider_id) || !allowSources.has(tl.receipt.source_class)) {
      return abort('denied', 'unallowlisted_source');
    }
    for (const item of tl.context.timeline ?? []) {
      const sanitized = sanitizeForRsiClassifier(item.compact_summary || '');
      if (!sanitized) continue;
      if (classifiedChars + sanitized.length > budget.max_classified_chars) {
        return abort('budget_exceeded', 'budget_exceeded');
      }
      classifiedChars += sanitized.length;
      stagedItems.push({
        turn_id: item.turn_id,
        event_kind: item.event_kind,
        sanitized_summary: sanitized,
        has_error: Boolean(item.has_error),
      });
    }
  }

  let decisionTurns = 0;
  let compensatoryTurns = 0;
  const grouped = new Map<RsiFrictionCategory, { count: number; evidence: string[] }>();

  for (const entry of stagedItems) {
    classifierInvocations += 1;
    const verdict = classify(entry);
    if (verdict.kind === 'owner_decision') {
      decisionTurns += 1;
    } else if (verdict.kind === 'compensatory_friction') {
      compensatoryTurns += 1;
      const bucket = grouped.get(verdict.category) ?? { count: 0, evidence: [] };
      bucket.count += 1;
      if (bucket.evidence.length < 3) bucket.evidence.push(entry.sanitized_summary.slice(0, 180));
      grouped.set(verdict.category, bucket);
    }
  }

  const totalSamples = Math.max(1, stagedItems.length);
  const windowLabel = sanitizeForRsiClassifier(options.observedWindow || 'manual_7d_window') || 'manual_7d_window';
  const observations: RsiRedactedObservation[] = [];
  const candidates: RsiSuggestionCandidate[] = [];

  const sortedCategories = [...grouped.entries()].sort((a, b) => b[1].count - a[1].count).slice(0, 5);
  for (const [category, info] of sortedCategories) {
    const spec = CATEGORY_CATALOG[category];
    const fingerprint = `rsi.${category}`;
    const digest = createHash('sha256')
      .update(`${binding.goal_id}:${fingerprint}:${windowLabel}`)
      .digest('hex')
      .slice(0, 12);
    observations.push({
      source_kind: 'trajectory_friction',
      category,
      fingerprint,
      observed_window: windowLabel,
      frequency_count: info.count,
      sample_denominator: {
        human_or_turn_samples: stagedItems.length,
        compensatory_turns: compensatoryTurns,
        decision_turns: decisionTurns,
      },
      redacted_evidence: info.evidence,
      target_layer: spec.target_layer,
    });
    candidates.push({
      proposal_id: `rsi_${digest}`,
      fingerprint,
      source_kind: 'trajectory_friction',
      evidence_level: 'observed',
      frequency_count: info.count,
      sample_human_turns: totalSamples,
      title: spec.title,
      problem_summary: `Observed ${info.count}/${totalSamples} compensatory ${category} turns in ${windowLabel} (decisions=${decisionTurns}).`,
      root_cause: spec.root_cause,
      proposed_solution: spec.proposed_solution,
      target_layer: spec.target_layer,
      draft: {
        kind: 'artifact_draft',
        affected_artifacts: spec.affected_artifacts,
        verification_plan: spec.verification_plan,
        falsification_criterion: 'Halt surfacing if 7-day compensatory turn share or <30% adoption fails for 2 weeks.',
      },
    });
  }

  const latencyMs = Math.max(0, clock() - startedAt);
  return {
    schema_version: RSI_MINER_RESULT_SCHEMA,
    ok: true,
    status: 'completed',
    reason_code: 'ok',
    advisory_only: true,
    scheduling_authorized: false,
    raw_log_fallback_used: false,
    observations,
    proposal_candidates: candidates,
    cost_receipt: {
      declared_budget: budget,
      measured: {
        provider_calls: providerCalls,
        classified_chars: classifiedChars,
        classifier_invocations: classifierInvocations,
        latency_ms: latencyMs,
        within_budget:
          providerCalls <= budget.max_provider_calls &&
          classifiedChars <= budget.max_classified_chars &&
          latencyMs <= budget.max_latency_ms,
      },
    },
  };
}

export interface RsiWeeklyWindowSample {
  window_id: string;
  human_turns: number;
  compensatory_turns: number;
  adopted_count: number;
  dismissed_count: number;
  deferred_count: number;
  open_count: number;
  subtractive_adopted_count: number;
  seven_day_recurrence_count: number;
}

export interface RsiSevenDayReflectReport {
  schema_version: typeof RSI_REFLECT_REPORT_SCHEMA;
  goal_id: string;
  baseline_compensatory_share: number | null;
  current_compensatory_share: number | null;
  compensatory_share_delta: number | null;
  seven_day_friction_recurrence: number;
  adoption_rate: number | null;
  decision_coverage: number | null;
  subtractive_ratio: number | null;
  counts: {
    eligible: number;
    decided: number;
    adopted: number;
    dismissed: number;
    deferred: number;
    open: number;
  };
  qualified_window: boolean;
  halt_automatic_surfacing: boolean;
  halt_reasons: string[];
  replaces_sessionbench: false;
}

function ratioOrNull(num: number, den: number): number | null {
  return den > 0 ? num / den : null;
}

export function evaluateRsiSevenDayReflect(params: {
  goal_id: string;
  baseline: Pick<RsiWeeklyWindowSample, 'window_id' | 'human_turns' | 'compensatory_turns'>;
  current: RsiWeeklyWindowSample;
  prior_week?: RsiWeeklyWindowSample;
}): RsiSevenDayReflectReport {
  const { baseline, current, prior_week } = params;
  const baseShare = ratioOrNull(baseline.compensatory_turns, baseline.human_turns);
  const curShare = ratioOrNull(current.compensatory_turns, current.human_turns);
  const decided = current.adopted_count + current.dismissed_count;
  const eligible = decided + current.deferred_count + current.open_count;
  const adoptionRate = ratioOrNull(current.adopted_count, decided);
  const decisionCoverage = ratioOrNull(decided, eligible);
  const subtractiveRatio = ratioOrNull(current.subtractive_adopted_count, current.adopted_count);

  // Per RFC #12630 / #12679: zero-denominator weeks yield null (N/A) and never qualify or count toward streaks.
  const qualifiedWindow = baseShare !== null && curShare !== null && adoptionRate !== null && decisionCoverage !== null;
  const haltReasons: string[] = [];

  if (qualifiedWindow && prior_week) {
    const priorDecided = prior_week.adopted_count + prior_week.dismissed_count;
    const priorAdoption = ratioOrNull(prior_week.adopted_count, priorDecided);
    const priorShare = ratioOrNull(prior_week.compensatory_turns, prior_week.human_turns);
    if (priorAdoption !== null && priorAdoption < 0.3 && adoptionRate < 0.3) {
      haltReasons.push('two_consecutive_weeks_adoption_below_30pct');
    }
    if (priorShare !== null && priorShare >= baseShare && curShare >= baseShare) {
      haltReasons.push('two_consecutive_weeks_no_compensatory_share_reduction');
    }
  }

  return {
    schema_version: RSI_REFLECT_REPORT_SCHEMA,
    goal_id: params.goal_id,
    baseline_compensatory_share: baseShare,
    current_compensatory_share: curShare,
    compensatory_share_delta: baseShare !== null && curShare !== null ? curShare - baseShare : null,
    seven_day_friction_recurrence: current.seven_day_recurrence_count,
    adoption_rate: adoptionRate,
    decision_coverage: decisionCoverage,
    subtractive_ratio: subtractiveRatio,
    counts: {
      eligible,
      decided,
      adopted: current.adopted_count,
      dismissed: current.dismissed_count,
      deferred: current.deferred_count,
      open: current.open_count,
    },
    qualified_window: qualifiedWindow,
    halt_automatic_surfacing: haltReasons.length > 0,
    halt_reasons: haltReasons,
    replaces_sessionbench: false,
  };
}
