import { historyTurnResult, isValidatedWork } from '../../../../../../../loopx/control_plane/turn_driver/turn_result.ts';
import type { UserQuestion } from '../types.js';
import type { StewardTaskRecord } from '../../steward-dispatch.js';
import type { ThreadManager } from '../../threads.js';
import { boundedVisibleText } from './core.js';

const reasonSummaries = {
  owner_step_money: '这项操作涉及费用，需要你确认。',
  owner_step_outward: '这项操作会对外发送或发布内容，需要你确认。',
  owner_step_irreversible: '这项操作无法撤销，需要你确认。',
  permission_escalation: '任务需要的权限超出了当前 Goal 的授权。',
  workspace_boundary: '目标目录在当前 Goal 的工作区之外。',
  tool_approval: '工具需要你授权才能继续执行。',
  plan_confirmation: '执行这份计划前需要你确认。',
  user_decision: '需要你决定下一步如何处理。',
};

export type GoalGateReasonCode = keyof typeof reasonSummaries;

export function gateReason(reasonCode: GoalGateReasonCode) {
  return { reasonCode, reasonSummary: reasonSummaries[reasonCode] };
}

export function approvalReason(kind: unknown, fallback: GoalGateReasonCode = 'tool_approval') {
  if (kind === 'cwd_outside_goal_workspace' || kind === 'workspace_boundary') return gateReason('workspace_boundary');
  if (kind === 'permission_escalation' || kind === 'permission_escalation_denied') return gateReason('permission_escalation');
  return gateReason(fallback);
}

export type GateDecision = 'approve' | 'defer' | 'reject' | 'answer' | 'cancel';
export type GoalInlineTurnSource = 'co_create' | 'auto_turn';
export type GoalInlineTurnStatus =
  | 'running' | 'queued' | 'completed' | 'verified' | 'repair_required' | 'replan_required'
  | 'needs_user' | 'paused' | 'idle' | 'user_intervened' | 'cancelled' | 'failed';
export type GoalInlineTurnGateKind = 'task_plan' | 'tool_approval' | 'input_request' | 'core_proposal';

export interface GoalInlineTurnArtifact {
  label: string;
  href?: string;
  kind?: 'pr' | 'file' | 'link' | 'test' | 'screenshot';
}

export interface GoalInlineTurnsCoverage {
  scope: 'goal' | 'conversation';
  bounded: boolean;
  sessionsInspected: number;
  sessionsTotal: number;
  turnsReturned: number;
  truncated: boolean;
  autoCountExact?: boolean;
  turnNumbersExact?: boolean;
}

export interface GoalInlineTurnGate {
  gateId: string;
  prompt: string;
  kind: GoalInlineTurnGateKind;
  supportedActions: GateDecision[];
  questions?: UserQuestion[];
  approvalDeferred?: boolean;
  reasonCode?: GoalGateReasonCode | null;
  reasonSummary?: string | null;
}

export interface GoalInlineTurnItem {
  id: string;
  turnNumber: number;
  source: GoalInlineTurnSource;
  title: string;
  status: GoalInlineTurnStatus;
  startedAt: string;
  updatedAt: string;
  elapsedMs: number | null;
  tokensUsed: number | null;
  phase?: string | null;
  executorLabel?: string | null;
  objective?: string | null;
  rationale?: string | null;
  evidenceSummary?: string | null;
  progressRecovered?: true;
  progressRecoveryPhase?: 'durable_writeback' | 'quota_spend' | 'scheduler_apply';
  artifacts?: GoalInlineTurnArtifact[];
  verifyNodeLabel?: string | null;
  gate?: GoalInlineTurnGate | null;
  threadId?: string | null;
  parentThreadId?: string | null;
  runId?: string | null;
}

export interface GoalQuotaBudgetSnapshot {
  completedTodos: number;
  totalTodos: number;
  autoTurnCount: number;
  coCreateRoundCount: number;
  tokensUsed: number | null;
  tokenBudget: number | null;
  budgetRatio: number | null;
  stopConditions: string[];
  quotaAvailable: boolean;
}

export type Row = Record<string, any>;
export const rows = (value: unknown): Row[] => Array.isArray(value)
  ? value.filter(v => v && typeof v === 'object' && !Array.isArray(v)) : [];
const text = (v: unknown) => typeof v === 'string' && v.trim() ? v.trim() : null;
const count = (n: unknown) => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0 ? n : null;
const elapsed = (start: string, end: string) => count(Date.parse(end) - Date.parse(start));
const tokens = (r: Row) => count(r.tokens_used) ?? count(r.usage?.total_tokens) ?? count(r.token_usage?.total_tokens);
const time = (v: unknown) => typeof v === 'string' && Number.isFinite(Date.parse(v)) ? v : null;

export function workbenchGate(task: StewardTaskRecord, manager: ThreadManager): GoalInlineTurnGate | null {
  if (task.status === 'awaiting_approval') {
    const reason = task.ownerStep ? gateReason(`owner_step_${task.ownerStep}`) : gateReason('plan_confirmation');
    return { gateId: 'task:' + task.id, kind: 'task_plan', prompt: task.objective,
      supportedActions: task.approvalDeferred ? ['approve'] : ['approve', 'defer'],
      approvalDeferred: !!task.approvalDeferred, ...reason };
  }
  if (task.status !== 'running' || !task.threadId) return null;
  const current = (v: { threadId: string; turnId: string }) =>
    v.threadId === task.threadId && (!task.lastTurnId || v.turnId === task.lastTurnId);
  const approval = manager.listPendingApprovals().find(current);
  if (approval) {
    const supportedActions: GateDecision[] = [];
    if (!task.readonly && approval.options?.some(o => o.kind === 'allow_once')) supportedActions.push('approve');
    if (approval.options?.some(o => o.kind === 'reject_once')) supportedActions.push('reject');
    return { gateId: 'approval:' + approval.approvalId, kind: 'tool_approval', prompt: approval.title,
      supportedActions, ...approvalReason(approval.kind) };
  }
  const input = manager.inputs.listPending().find(current);
  if (!input) return null;
  return { gateId: 'input:' + input.inputId, kind: 'input_request',
    questions: input.request.questions,
    supportedActions: task.readonly && input.request.kind === 'plan' ? ['cancel'] : ['answer', 'cancel'],
    ...gateReason(input.request.kind === 'plan' ? 'plan_confirmation' : 'user_decision'),
    prompt: input.request.plan || input.request.questions.map(q => q.question).join('\n') || input.request.title };
}

export function workbenchTurn(task: StewardTaskRecord, manager: ThreadManager, tokensUsed: number | null): GoalInlineTurnItem {
  const gate = workbenchGate(task, manager);
  const startedAt = task.startedAt ?? task.createdAt;
  const status = task.status;
  return {
    id: 'co_create:' + task.id, turnNumber: 0, source: 'co_create', title: task.title,
    status: gate || status === 'awaiting_approval' ? 'needs_user' : status === 'queued_workspace' ? 'queued'
      : status === 'dispatch_unconfirmed' ? 'paused'
      : status,
    phase: status, startedAt, updatedAt: task.updatedAt,
    elapsedMs: task.startedAt ? elapsed(startedAt, task.settledAt ?? new Date().toISOString()) : null,
    executorLabel: task.agent, objective: task.objective, evidenceSummary: task.resultSummary ?? task.errorMessage,
    tokensUsed, threadId: task.threadId,
    parentThreadId: task.returnRoute?.parentThreadId
      ?? (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId ?? null : null),
    runId: task.lastTurnId, gate,
  };
}

export function actionGate(proposal: Row, goalId: string): GoalInlineTurnGate | null {
  if (proposal.context?.binding_id || !text(proposal.proposal_id) || !text(proposal.summary) || proposal.stale || proposal.action_kind === 'operation.execute'
    || !['preview_ready', 'previewed', 'pending', 'awaiting_confirmation'].includes(proposal.status)
    || proposal.context?.goal_id !== goalId
    || (proposal.normalized_parameters?.goal_id && proposal.normalized_parameters.goal_id !== goalId)) return null;
  const supportedActions: GateDecision[] = [];
  const actions = proposal.supported_actions;
  const supports = (action: string) => actions === undefined || (Array.isArray(actions) && actions.includes(action));
  if ((proposal.status === 'preview_ready' || actions !== undefined)
    && (supports('apply') || supports('approve'))) supportedActions.push('approve');
  if (proposal.status === 'preview_ready' && supports('defer')) supportedActions.push('defer');
  return { kind: 'core_proposal', supportedActions, gateId: 'action:' + proposal.proposal_id, prompt: proposal.summary,
    ...approvalReason(proposal.gate?.kind ?? proposal.reason, 'user_decision') };
}

const failed = (value: unknown) => value === 'failed' || value === 'error' || value === 'timed_out';

function nativeStatus(native: Row, goal: string, agent?: string): GoalInlineTurnItem['status'] {
  const kind = historyTurnResult(native, goal, agent);
  if (isValidatedWork(kind)) return 'verified';
  if (kind === 'repair_required' || kind === 'replan_required') return kind;
  if (kind === 'user_action_required') return 'needs_user';
  return kind === 'wait' || !kind ? 'idle' : 'failed';
}

export interface CoreTurnsProjection {
  turns: GoalInlineTurnItem[];
  sessionTurnCounts: Map<string, number>;
  hasUnlinkedRunTurns: boolean;
}

/** Project managed auto turns and track per-session membership for exact total calculation. */
export function projectCoreTurns(goal: Row, attention: Row, snapshots: Row[], proposals: Row[]): CoreTurnsProjection {
  const todos = [...rows(attention.agent_todos?.items), ...rows(attention.user_todos?.items)];
  const result = new Map<string, GoalInlineTurnItem>();
  const byInstance = new Map<string, string>();
  const sessions = new Map<string, string>();
  const inspectedSessionIds = new Set(
    snapshots.map(s => text(s.session?.session_id)).filter((id): id is string => !!id),
  );
  const nativeTerminals = new Set<string>();
  const proposalTurns = new Map<string, string>();
  // A recovery is a current Core history projection, never a terminal receipt or a run.
  type Recovery = { at: string; summary?: string; phase?: GoalInlineTurnItem['progressRecoveryPhase'] };
  function add(row: Row, sid?: string, recovery?: Recovery, agent?: string) {
    if (row.goal_id && row.goal_id !== goal.id) return;
    const execution = row.response?.native_loopx ?? row.native_loopx;
    const native = execution ?? {};
    const lineage = native.receipt?.lineage;
    if (lineage?.goal_id && lineage.goal_id !== goal.id) return;
    const instance = text(row.turn_instance_id ?? row.loopx_request?.turn_instance_id ?? native.turn_instance_id);
    const turnId = text(row.turn_id) ?? (instance && byInstance.get(instance)) ?? text(row.run_id);
    if (!turnId) return;
    const previousSession = sessions.get(turnId);
    const prior = !sid || previousSession === sid ? result.get(turnId) : undefined;
    const at = time(row.completed_at) ?? time(row.updated_at) ?? time(row.generated_at);
    if (!sid && prior?.progressRecovered && (row.session_id && row.session_id !== previousSession
      || !at || Date.parse(at) <= Date.parse(prior.updatedAt))) return;
    if (instance) byInstance.set(instance, turnId);
    if (sid) sessions.set(turnId, sid);
    else if (!previousSession && text(row.session_id) && inspectedSessionIds.has(text(row.session_id)!)) {
      sessions.set(turnId, text(row.session_id)!);
    }
    for (const p of rows(row.response?.proposals)) {
      if (text(p.proposal_id)) proposalTurns.set(p.proposal_id, turnId);
    }

    const startedAt = prior?.startedAt ?? time(row.started_at) ?? time(row.created_at) ?? time(row.generated_at);
    if (!startedAt) return;
    const updatedAt = at ?? prior?.updatedAt ?? startedAt;
    const todo = text(lineage?.todo_id ?? native.todo_completion?.todo_id ?? native.route?.selected_todo_id ?? row.selected_todo_id ?? row.loopx_request?.todo_id ?? row.todo_id);
    const objective = text(todos.find(t => t.todo_id === todo)?.text) ?? text(row.objective) ?? todo;
    const state = native.status ?? row.result_status ?? row.status;
    const phases = native.receipt?.completed_phases;
    const phase = Array.isArray(phases) ? phases.at(-1) : null;
    // Run summaries can enrich a managed terminal but cannot upgrade its result.
    const terminal = execution != null && (native.result_kind != null || native.receipt != null
      || native.ok != null || ['committed', 'verified', 'passed', 'failed', 'stopped'].includes(state));
    if (sid) {
      if (terminal) nativeTerminals.add(turnId);
      else nativeTerminals.delete(turnId);
    }
    const reported = ['cancelled', 'interrupted'].includes(row.status) || ['cancelled', 'interrupted'].includes(state)
      ? 'cancelled' : native.result_kind === 'user_action_required' || row.operator_gate?.required === true || state === 'needs_user'
      ? 'needs_user' : native.ok === false || failed(state) || failed(row.status) ? 'failed'
      : !sid && prior && nativeTerminals.has(turnId) ? prior.status
      : terminal ? nativeStatus(native, goal.id, agent)
      : !execution && ['verified', 'passed'].includes(state) ? 'verified'
      : ['running', 'starting', 'in_progress'].includes(state) ? 'running'
      : state === 'queued' ? 'queued' : state === 'paused' ? 'paused'
      : 'idle';
    const recovered = recovery && (reported === 'idle' || reported === 'failed')
      && (row.status === 'idle' || row.status === 'completed' && native.ok === false);
    const status = recovered ? 'idle' : reported;
    const evidence = text(native.validation?.summary ?? row.evidence_summary ?? row.validation?.summary
      ?? native.host_evidence?.validation_evidence?.[0] ?? row.answer);
    const artifacts = rows(row.artifacts ?? native.artifacts).flatMap(a => {
      const label = text(a.label);
      if (!label) return [];
      const href = text(a.href);
      return [{ label, ...(href && /^https?:\/\//i.test(href) ? { href } : {}) }];
    });
    const work = native.host_evidence?.work_evidence;
    if (Array.isArray(work)) {
      for (const label of work) if (text(label)) artifacts.push({ label: boundedVisibleText(label, 180) });
    }
    result.set(turnId, {
      id: 'auto_turn:' + turnId, turnNumber: 0, source: 'auto_turn', status,
      title: text(row.title) ?? objective ?? prior?.title ?? text(goal.display_name) ?? goal.id,
      phase: text(row.phase ?? row.lifecycle_phase ?? native.phase ?? phase ?? state) ?? prior?.phase,
      startedAt, updatedAt: recovered ? recovery.at : updatedAt, elapsedMs: count(row.elapsed_ms ?? native.elapsed_ms)
        ?? elapsed(startedAt, status === 'running' ? new Date().toISOString() : updatedAt),
      tokensUsed: tokens(native) ?? tokens(row) ?? prior?.tokensUsed ?? null,
      executorLabel: text(row.executor_endpoint_id ?? row.agent_id) ?? prior?.executorLabel,
      objective: objective ?? prior?.objective, rationale: text(row.rationale ?? row.recommended_action) ?? prior?.rationale,
      ...(recovered ? {
        progressRecovered: true,
        ...(recovery.phase ? { progressRecoveryPhase: recovery.phase } : {}),
        evidenceSummary: recovery.summary ? boundedVisibleText(recovery.summary, 800) : undefined,
      } : { evidenceSummary: evidence ? boundedVisibleText(evidence, 800) : prior?.evidenceSummary }),
      artifacts: artifacts.length ? artifacts : prior?.artifacts,
      verifyNodeLabel: text(row.verify_node_label ?? native.validation?.node_label) ?? prior?.verifyNodeLabel,
      runId: text(row.run_id) ?? prior?.runId ?? turnId,
    });
  }
  for (const { session, messages, active_turn, turns } of snapshots) {
    const grouped = new Map<string, Row>();
    const recovery = new Map<string, Recovery>();
    for (const msg of rows(messages)) {
      const id = text(msg.turn_id);
      if (!id || id !== msg.turn_id || (msg.session_id != null && msg.session_id !== session.session_id)) continue;
      if (msg.origin === 'native_loopx' && msg.role === 'user') {
        grouped.set(id, { ...msg, status: 'idle' });
        recovery.delete(id);
      }
      const entry = grouped.get(id);
      if (!entry || msg.role !== 'agent') continue;
      Object.assign(entry, { answer: msg.text, updated_at: msg.created_at });
      const at = time(msg.created_at);
      if (!at || !session.session_id || session.goal_id !== goal.id
        || (goal.goal_instance_id != null && goal.goal_instance_id !== session.goal_instance_id)
        || session.active_turn_id === id || active_turn?.turn_id === id) continue;
      if (msg.progress_recovered === true && msg.message_id === 'managed.' + id + '.completed' && msg.origin == null) {
        const phase = msg.progress_recovery_phase;
        recovery.set(id, { at, summary: text(msg.progress_summary) ?? undefined,
          phase: phase === 'durable_writeback' || phase === 'quota_spend' || phase === 'scheduler_apply' ? phase : undefined });
      }
      const saved = recovery.get(id);
      if (saved && msg.message_id === 'settled.' + id && msg.origin === 'native_loopx'
          && Date.parse(at) >= Date.parse(saved.at)) {
        recovery.set(id, { ...saved, at, summary: text(msg.text) ?? undefined });
      }
    }
    for (const turn of [...rows(turns), ...rows([active_turn])]) {
      if (turn.session_id != null && turn.session_id !== session.session_id) continue;
      if (turn.origin === 'native_loopx' || turn.loopx_request?.operation === 'native_turn') {
        grouped.set(turn.turn_id, { ...grouped.get(turn.turn_id), ...turn });
      }
    }
    for (const row of grouped.values()) {
      add({ executor_endpoint_id: session.executor_endpoint_id ?? session.agent_id, ...row },
        session.session_id, recovery.get(row.turn_id), session.managed_agent_id);
    }
  }
  for (const run of rows(goal.latest_runs)) {
    if (run.turn_id || run.turn_instance_id || run.source === 'auto_turn') add(run);
  }
  for (const proposal of proposals) {
    const gate = actionGate(proposal, goal.id);
    const id = text(proposal.context?.turn_id ?? proposal.turn_id) ?? proposalTurns.get(proposal.proposal_id);
    if (!gate || !id) continue;
    const item = result.get(id);
    if (item && (!proposal.context.session_id || sessions.get(id) === proposal.context.session_id)) {
      delete item.progressRecovered;
      delete item.progressRecoveryPhase;
      item.gate = gate;
      item.status = 'needs_user';
    }
  }
  const sessionTurnCounts = new Map<string, number>();
  let hasUnlinkedRunTurns = false;
  for (const turnId of result.keys()) {
    const sid = sessions.get(turnId);
    if (sid) sessionTurnCounts.set(sid, (sessionTurnCounts.get(sid) ?? 0) + 1);
    else hasUnlinkedRunTurns = true;
  }
  return { turns: [...result.values()], sessionTurnCounts, hasUnlinkedRunTurns };
}

/** Keep the original turn identity when a run receipt and its managed transcript overlap. */
export function coreTurns(goal: Row, attention: Row, snapshots: Row[], proposals: Row[]): GoalInlineTurnItem[] {
  return projectCoreTurns(goal, attention, snapshots, proposals).turns;
}

/**
 * Compute exact omitted native auto-turns outside the fetched tail window across all inspected sessions.
 * Fails closed (returns null) whenever session coverage is incomplete, any inspected session lacks a
 * verified Core native_turn_total, counts disagree with in-window rows, or unlinked run summaries exist.
 */
export function exactOmittedAutoTurns(
  snapshots: Row[],
  projection: Pick<CoreTurnsProjection, 'sessionTurnCounts' | 'hasUnlinkedRunTurns'>,
  sessionsComplete: boolean,
): number | null {
  if (!sessionsComplete || projection.hasUnlinkedRunTurns) return null;
  let omitted = 0;
  for (const snap of snapshots) {
    const total = count(snap.native_turn_total);
    const sid = text(snap.session?.session_id);
    if (total === null || !sid) return null;
    const inWindow = projection.sessionTurnCounts.get(sid) ?? 0;
    if (total < inWindow) return null;
    omitted += total - inWindow;
  }
  return omitted;
}

export interface MergeTurnsOffsets {
  autoTurnOffset?: number;
  turnNumberOffset?: number;
}

export function mergeTurns(
  goal: Row,
  attention: Row,
  quotaRow: Row | undefined,
  auto: GoalInlineTurnItem[],
  co: GoalInlineTurnItem[],
  offsets?: MergeTurnsOffsets,
) {
  const turnNumberOffset = count(offsets?.turnNumberOffset) ?? 0;
  const autoTurnOffset = count(offsets?.autoTurnOffset) ?? 0;
  const turns = [...auto, ...co].sort((a, b) => Date.parse(a.startedAt) - Date.parse(b.startedAt) || a.id.localeCompare(b.id))
    .map((item, i) => ({ ...item, turnNumber: turnNumberOffset + i + 1 }));
  const groups = [attention.agent_todos, attention.user_todos].filter(Boolean);
  const quota = quotaRow?.quota ?? attention.quota ?? goal.quota;
  const tokensUsed = tokens(quota ?? {}) ?? tokens(goal);
  const tokenBudget = count(quota?.token_budget) ?? count(goal.native_token_budget);
  const stop = [quotaRow?.project_asset?.stop_condition, attention.project_asset?.stop_condition, goal.stop_condition,
    quota?.stop_condition, ...(Array.isArray(quota?.stop_conditions) ? quota.stop_conditions : []),
    quota?.state && quota.state !== 'eligible' ? quota.reason : null];
  const budget: GoalQuotaBudgetSnapshot = {
    completedTodos: groups.reduce((n, g) => n + (count(g.done_count) ?? rows(g.items).filter(t => t.status === 'done').length), 0),
    totalTodos: groups.reduce((n, g) => n + (count(g.total_count) ?? rows(g.items).length), 0),
    autoTurnCount: auto.length + autoTurnOffset, coCreateRoundCount: co.length,
    tokensUsed, tokenBudget, budgetRatio: tokenBudget && tokensUsed !== null ? tokensUsed / tokenBudget : null,
    stopConditions: [...new Set(stop.filter((s): s is string => !!text(s)))],
    quotaAvailable: !!quota && typeof quota === 'object' && !Array.isArray(quota),
  };
  return { turns, budget };
}
