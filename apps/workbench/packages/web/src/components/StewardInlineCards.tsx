import { planTaskSummary } from './LoopInlineTaskCards';
import { useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { normalizeUserQuestions } from '../user-questions';
import {
  ApiError,
  type AgentLogin,
  type Api,
  type StewardEscalationReason,
  type StewardInlineCard,
  type StewardOwnerStep,
} from '../api';
import {
  ActionError,
  cancelCoreAction,
  deferCoreAction,
  deriveCoreActionActions,
  executeCoreActionProposal,
  regenerateCoreAction,
  rejectCoreAction,
  sanitizeProposalParameters,
  type CoreActionCardAction,
  type CoreActionKind,
  type CoreActionProposal,
} from '../loopx/actions';
import type { ManagerMessage } from '../loopx/manager';
import {
  cleanCardDisplayText,
  formatQuestionPreview,
  formatScopeFolderTail,
  redactRawPathsInText,
} from '../loopx/supervision';
import { formatFreeTextQuestionTitle } from '../loopx/steward-board';
import { AgentLoginPanel } from './AgentLoginPanel';
import { IconClose } from './icons';

const BACKGROUND_ROUND_RE =
  /^\s*(?:📋\s*\u7763\u529e|\[(?:background|supervision|steward\.background|continuous_monitor)\]|<persona-supervision-round\s*\/>)/i;

export function isBackgroundStewardMessage(message: ManagerMessage): boolean {
  return BACKGROUND_ROUND_RE.test(message.text);
}

export type StewardMessageGroup =
  | { kind: 'message'; message: ManagerMessage }
  | { kind: 'background_fold'; id: string; messages: ManagerMessage[] };

/**
 * Group consecutive background/supervision messages into muted collapsible folds while
 * keeping every genuine user exchange open and immediately visible.
 */
export function groupStewardMessages(messages: ManagerMessage[]): StewardMessageGroup[] {
  const out: StewardMessageGroup[] = [];
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i]!;
    if (isBackgroundStewardMessage(msg)) {
      const grouped: ManagerMessage[] = [msg];
      // Include the immediate agent follow-up belonging to that background trigger if present.
      if (msg.role === 'user' && i + 1 < messages.length && messages[i + 1]!.role === 'agent') {
        grouped.push(messages[++i]!);
      }
      const prev = out.at(-1);
      if (prev && prev.kind === 'background_fold') {
        prev.messages.push(...grouped);
      } else {
        out.push({ kind: 'background_fold', id: `bg-${msg.id}`, messages: grouped });
      }
    } else {
      out.push({ kind: 'message', message: msg });
    }
  }
  return out;
}

function ownerStepLabel(step: StewardOwnerStep): string {
  switch (step) {
    case 'money':
      return t('loopx.stewardCard.ownerStep.money');
    case 'outward':
      return t('loopx.stewardCard.ownerStep.outward');
    case 'irreversible':
      return t('loopx.stewardCard.ownerStep.irreversible');
  }
}

export type CoreActionBadgeTone = 'accent' | 'info' | 'warn' | 'danger';

export function coreActionKindLabel(actionKind: CoreActionKind): string {
  switch (actionKind) {
    case 'goal.acceptance.check':
      return t('loopx.coreAction.kind.goal.acceptance.check');
    case 'goal.create':
      return t('loopx.coreAction.kind.goal.create');
    case 'goal.update':
      return t('loopx.coreAction.kind.goal.update');
    case 'goal.lifecycle':
      return t('loopx.coreAction.kind.goal.lifecycle');
    case 'todo.create':
      return t('loopx.coreAction.kind.todo.create');
    case 'todo.update':
      return t('loopx.coreAction.kind.todo.update');
    case 'agent.bind':
      return t('loopx.coreAction.kind.agent.bind');
    case 'heartbeat.bind':
      return t('loopx.coreAction.kind.heartbeat.bind');
    case 'monitor.create':
      return t('loopx.coreAction.kind.monitor.create');
    case 'monitor.update':
      return t('loopx.coreAction.kind.monitor.update');
    case 'gate.resolve':
      return t('loopx.coreAction.kind.gate.resolve');
    case 'run.correct':
      return t('loopx.coreAction.kind.run.correct');
    case 'operation.execute':
      return t('loopx.coreAction.kind.operation.execute');
    case 'pr.merge':
      return t('loopx.coreAction.kind.pr.merge');
    case 'team.plan':
      return t('loopx.coreAction.kind.team.plan');
  }
}

export function coreActionBadgeTone(actionKind: CoreActionKind): CoreActionBadgeTone {
  switch (actionKind) {
    case 'operation.execute':
    case 'pr.merge':
      return 'danger';
    case 'goal.lifecycle':
    case 'gate.resolve':
    case 'run.correct':
      return 'warn';
    case 'goal.acceptance.check':
    case 'agent.bind':
    case 'heartbeat.bind':
    case 'monitor.create':
    case 'monitor.update':
      return 'info';
    case 'goal.create':
    case 'goal.update':
    case 'todo.create':
    case 'todo.update':
    case 'team.plan':
      return 'accent';
  }
}

function formatParamValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'string') return value.length > 80 ? `${value.slice(0, 79)}…` : value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) {
    const joined = value.map((item) => formatParamValue(item)).filter(Boolean).join(', ');
    return joined.length > 80 ? `${joined.slice(0, 79)}…` : joined;
  }
  try {
    const s = JSON.stringify(value);
    return s.length > 80 ? `${s.slice(0, 79)}…` : s;
  } catch {
    return '';
  }
}

function summarizeProposalParams(parameters: Record<string, unknown>): Array<{ key: string; value: string }> {
  const safe = sanitizeProposalParameters(parameters);
  const out: Array<{ key: string; value: string }> = [];
  for (const [key, rawVal] of Object.entries(safe)) {
    if (key === 'goal_id') continue;
    const formatted = formatParamValue(rawVal);
    if (!formatted) continue;
    out.push({ key, value: formatted });
    if (out.length >= 6) break;
  }
  return out;
}

export interface CoreActionProposalCardProps {
  proposal: CoreActionProposal;
  token: string | undefined;
  onChanged: () => void;
  onOpenGoal?: (goalId: string) => void;
  onProposalUpdated?: (next: CoreActionProposal) => void;
  onDismiss?: (proposalId: string) => Promise<unknown> | void;
}

function coreActionLabel(
  action: CoreActionCardAction,
  state: { isStale: boolean; isGated: boolean; status: string },
): string {
  switch (action) {
    case 'apply':
      return t('loopx.coreAction.apply');
    case 'reject':
      return t('loopx.coreAction.reject');
    case 'defer':
      return t('loopx.coreAction.defer');
    case 'cancel':
      return t('loopx.coreAction.cancel');
    case 'regenerate':
      if (state.isGated) return t('loopx.coreAction.recheck');
      if (state.status === 'failed') return t('loopx.coreAction.retryApply');
      return t('loopx.coreAction.apply');
    case 'dismiss':
      return t('loopx.coreAction.dismiss');
  }
}

const INTERNAL_DRY_RUN_EVIDENCE_RE = /^Canonical LoopX .*dry-run validated/i;

function visibleCoreActionEvidence(evidence: string[]): string[] {
  return evidence.filter((line) => !INTERNAL_DRY_RUN_EVIDENCE_RE.test(line.trim()));
}

/**
 * Reusable approval card for all 15 Core TypedActions (`StewardInlineCards` + `GoalDetails`).
 * Drives visible actions strictly from Core's real state machine & `availableTransitions`,
 * completing reviewed stale/drifted actions in one click via refresh + safety check + apply,
 * while stopping safely on gates or changed intent.
 */
/**
 * Format an ISO timestamp compactly (`YYYY-MM-DD HH:mm` or `MM-DD HH:mm` within the same year)
 * so owners can immediately spot whether a pending proposal is fresh or historical.
 */
export function formatProposalTimestamp(iso: string | null | undefined, now: Date = new Date()): string | null {
  if (!iso || typeof iso !== 'string') return null;
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return null;
  const pad = (n: number) => String(n).padStart(2, '0');
  const year = parsed.getFullYear();
  const month = pad(parsed.getMonth() + 1);
  const day = pad(parsed.getDate());
  const hour = pad(parsed.getHours());
  const min = pad(parsed.getMinutes());
  return year === now.getFullYear()
    ? `${month}-${day} ${hour}:${min}`
    : `${year}-${month}-${day} ${hour}:${min}`;
}

/**
 * Derive a concise provenance label for a Core action proposal from its typed `context.kind`.
 */
export function proposalSourceLabel(proposal: Pick<CoreActionProposal, 'context'>): string | null {
  const kind = typeof proposal.context?.kind === 'string' ? proposal.context.kind.trim() : '';
  if (!kind) return null;
  if (kind === 'manager') return t('loopx.coreAction.sourceManager');
  if (kind === 'goal') return t('loopx.coreAction.sourceGoal');
  if (kind === 'todo') return t('loopx.coreAction.sourceTodo');
  return kind;
}

const CROSS_THREAD_DOCK_ONLY_KINDS = new Set<StewardInlineCard['kind']>([
  'free_text_question',
  'thread_approval',
  'thread_input',
  'supervision_alert',
  'review_escalated',
]);

/**
 * Partition Steward surface cards so cross-thread worker cards (`free_text_question`,
 * `thread_approval`, `thread_input`, `supervision_alert`, `review_escalated`) and
 * cross-Goal / historical Core proposals stay inside the `Needs you` board lane
 * instead of rendering twice at the bottom of the active Steward conversation.
 * Only immediate decisions directly owned by the active Steward session (`plan_approval`,
 * session-bound `core_action_proposal`, `concern_report`, `followup_due`) remain inline in-stream.
 */
export function partitionStewardSurfaceCards(
  cards: StewardInlineCard[],
  activeSessionId: string | null | undefined,
): { streamCards: StewardInlineCard[]; dockCards: StewardInlineCard[] } {
  const normalizedSession = typeof activeSessionId === 'string' && activeSessionId.trim()
    ? activeSessionId.trim()
    : null;
  const streamCards: StewardInlineCard[] = [];
  for (const card of cards) {
    if (card.kind === 'core_action_proposal') {
      if (normalizedSession && card.sourceSessionId === normalizedSession) {
        streamCards.push(card);
      }
      continue;
    }
    if (CROSS_THREAD_DOCK_ONLY_KINDS.has(card.kind)) {
      continue;
    }
    streamCards.push(card);
  }
  return { streamCards, dockCards: cards };
}

export function CoreActionProposalCard({
  proposal,
  token,
  onChanged,
  onOpenGoal,
  onProposalUpdated,
  onDismiss,
}: CoreActionProposalCardProps) {
  const [current, setCurrent] = useState<CoreActionProposal>(proposal);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(proposal.error);
  const [reviewNotice, setReviewNotice] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    setCurrent(proposal);
    setError(proposal.error);
    setReviewNotice(null);
    setDismissed(false);
  }, [
    proposal.proposalId,
    proposal.status,
    proposal.stale,
    proposal.updatedAt,
    proposal.error,
    proposal.gate?.kind,
    proposal.gate?.summary,
    proposal.gate?.nextAction,
    proposal.availableTransitions.join(','),
  ]);

  if (dismissed) return null;

  const isStale = current.stale || current.status === 'stale';
  const isGated = !isStale && (current.status === 'gated' || current.gate !== null);
  const isProtectedNoApply =
    !isStale &&
    (current.actionKind === 'operation.execute' ||
      (current.availableTransitions.length > 0 && !current.availableTransitions.includes('apply')));
  const allowedActions = deriveCoreActionActions(current);
  const tone = coreActionBadgeTone(current.actionKind);
  const paramEntries = summarizeProposalParams(current.parameters);
  const evidenceLines = visibleCoreActionEvidence(current.evidence);
  const sourceLabel = proposalSourceLabel(current);
  const createdLabel = formatProposalTimestamp(current.createdAt);
  const provenanceParts = [sourceLabel, createdLabel].filter((v): v is string => Boolean(v));

  const run = async (action: CoreActionCardAction) => {
    setBusy(action);
    setError(null);
    setReviewNotice(null);
    try {
      if (action === 'dismiss') {
        await onDismiss?.(current.proposalId);
        setDismissed(true);
        onChanged();
        return;
      }
      let next: CoreActionProposal;
      if (action === 'apply' || (action === 'regenerate' && !isGated)) {
        const result = await executeCoreActionProposal(token, current);
        next = result.proposal;
        if (result.outcome === 'needs_review') {
          if (result.reason === 'changed') {
            setReviewNotice(t('loopx.coreAction.changedReviewNotice'));
          } else if (result.reason === 'failed' && result.proposal.error) {
            setError(result.proposal.error);
          }
        }
      } else if (action === 'reject') {
        next = await rejectCoreAction(token, current.proposalId);
      } else if (action === 'defer') {
        next = await deferCoreAction(token, current.proposalId);
      } else if (action === 'cancel') {
        next = await cancelCoreAction(token, current.proposalId);
      } else {
        // Gated proposals only recheck readiness; never auto-apply across a gate.
        next = await regenerateCoreAction(token, current.proposalId);
      }
      setCurrent(next);
      onProposalUpdated?.(next);
      onChanged();
    } catch (err) {
      if (err instanceof ActionError && err.isStale) {
        const staleProposal: CoreActionProposal = err.proposal ?? {
          ...current,
          status: 'stale',
          stale: true,
        };
        setCurrent(staleProposal);
        onProposalUpdated?.(staleProposal);
        setReviewNotice(t('loopx.coreAction.changedReviewNotice'));
      } else if (err instanceof ActionError && err.isGated) {
        const mergedGate = err.gate ?? err.proposal?.gate ?? current.gate;
        const gatedProposal: CoreActionProposal = err.proposal
          ? { ...err.proposal, gate: mergedGate }
          : {
              ...current,
              status: 'gated',
              gate: mergedGate,
            };
        setCurrent(gatedProposal);
        onProposalUpdated?.(gatedProposal);
        setError(mergedGate ? null : err.message);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusy(null);
    }
  };

  return (
    <section
      className={`steward-card is-core-action${isStale ? ' is-stale' : ''}${isGated ? ' is-gated' : ''}`}
      data-card-kind="core_action_proposal"
      data-action-kind={current.actionKind}
      data-proposal-id={current.proposalId}
      data-status={current.status}
      data-stale={isStale ? 'true' : 'false'}
      data-gated={isGated ? 'true' : 'false'}
    >
      <div className="steward-card-head">
        <span className={`steward-card-badge is-${tone}`}>{coreActionKindLabel(current.actionKind)}</span>
        {current.riskLevel === 'high' && (
          <span className="steward-card-badge is-danger">{t('loopx.coreAction.riskHigh')}</span>
        )}
        {current.goalId && (
          onOpenGoal ? (
            <button
              type="button"
              className="steward-card-chip is-link"
              onClick={() => onOpenGoal(current.goalId!)}
            >
              {current.goalId}
            </button>
          ) : (
            <span className="steward-card-chip">{current.goalId}</span>
          )
        )}
        {provenanceParts.length > 0 && (
          <span
            className="steward-card-provenance"
            data-proposal-source={sourceLabel ?? undefined}
            data-proposal-created-at={current.createdAt ?? undefined}
            title={current.createdAt ?? undefined}
          >
            {provenanceParts.join(' · ')}
          </span>
        )}
      </div>

      <div className="steward-card-title">{current.summary}</div>

      {paramEntries.length > 0 && (
        <dl className="steward-action-params">
          {paramEntries.map((entry) => (
            <div key={entry.key} className="steward-action-param">
              <dt>{entry.key}</dt>
              <dd>{entry.value}</dd>
            </div>
          ))}
        </dl>
      )}

      {evidenceLines.length > 0 && (
        <ul className="steward-card-list" aria-label={t('loopx.coreAction.evidenceTitle')}>
          {evidenceLines.map((line, idx) => (
            <li key={`${current.proposalId}-ev-${idx}`}>{line}</li>
          ))}
        </ul>
      )}

      {current.gate ? (
        <p className="steward-card-gate-notice" role="status" data-gate-kind={current.gate.kind}>
          {current.gate.summary}
          {current.gate.nextAction ? ` · ${current.gate.nextAction}` : ''}
        </p>
      ) : isProtectedNoApply ? (
        <p className="steward-card-gate-notice" role="status" data-gate-kind="protected_operation">
          {t('loopx.coreAction.protectedOperationHint')}
        </p>
      ) : isGated ? (
        <p className="steward-card-gate-notice" role="status" data-gate-kind="protected_action">
          {t('loopx.coreAction.gatedNotice')}
        </p>
      ) : null}

      {reviewNotice && (
        <p className="steward-card-stale-notice" role="status">
          {reviewNotice}
        </p>
      )}

      {error && (
        <p className="steward-card-err" role="alert">
          {error}
        </p>
      )}

      <div className="steward-card-actions">
        {allowedActions.map((action) => (
          <button
            key={action}
            type="button"
            className={`steward-card-btn${action === 'apply' || action === 'regenerate' ? ' is-primary' : ''}`}
            data-action={action}
            disabled={busy !== null}
            onClick={() => void run(action)}
          >
            {busy === action ? t('common.loading') : coreActionLabel(action, { isStale, isGated, status: current.status })}
          </button>
        ))}
        {current.goalId && onOpenGoal && (
          <button type="button" className="steward-card-link" onClick={() => onOpenGoal(current.goalId!)}>
            {t('loopx.coreAction.openGoal')}
          </button>
        )}
      </div>
    </section>
  );
}

function cardToCoreProposal(card: Extract<StewardInlineCard, { kind: 'core_action_proposal' }>): CoreActionProposal {
  const context: Record<string, unknown> = {};
  if (card.goalId) context.goal_id = card.goalId;
  if (card.contextKind) context.kind = card.contextKind;
  if (card.sourceSessionId) context.session_id = card.sourceSessionId;
  return {
    proposalId: card.proposalId,
    actionKind: card.actionKind,
    summary: card.summary,
    status: card.status,
    goalId: card.goalId,
    context,
    parameters: card.parameters,
    evidence: card.evidence,
    availableTransitions: card.availableTransitions,
    permissionClassification: card.permissionClassification,
    riskLevel: card.riskLevel,
    requiresConfirmation: card.requiresConfirmation,
    stale: card.stale,
    staleDetail: null,
    gate: card.gate,
    error: card.error,
    regeneratedFrom: card.regeneratedFrom,
    createdAt: card.createdAt,
    updatedAt: card.updatedAt,
    appliedAt: null,
    rejectedAt: null,
    deferredAt: null,
    cancelledAt: null,
  };
}

export type EscalationApprovalCardData = Extract<StewardInlineCard, { kind: 'escalation_approval' }>;

export interface EscalationResolvedReceipt {
  proposalId: string;
  title: string;
  decision: 'approve' | 'reject';
  threadId: string | null;
}

export interface EscalationDecisionErrorInfo {
  kind: 'expired' | 'already_decided' | 'not_found' | 'dispatch_failed' | 'network';
  message: string;
  disableActions: boolean;
}

export function escalationReasonLabel(reason: StewardEscalationReason): string {
  switch (reason) {
    case 'cwd_outside_goal_workspace':
      return t('loopx.stewardCard.escalation.reason.cwd_outside_goal_workspace');
    case 'permission_escalation':
      return t('loopx.stewardCard.escalation.reason.permission_escalation');
  }
}

export function formatEscalationPermissionMode(mode: string | null | undefined): string | null {
  if (!mode || typeof mode !== 'string') return null;
  const normalized = mode.trim().toLowerCase();
  if (!normalized) return null;
  switch (normalized) {
    case 'read_only':
    case 'readonly':
      return t('loopx.goal.perm.read_only');
    case 'ask':
      return t('permission.ask');
    case 'auto_edit':
      return t('permission.auto_edit');
    case 'workspace_auto':
      return t('loopx.goal.perm.workspace_auto');
    case 'workspace_open':
      return t('loopx.goal.perm.workspace_open');
    case 'full_access':
    case 'danger_full_access':
    case 'bypass_permissions':
    case 'yolo':
      return t('loopx.goal.perm.full_access');
    default:
      return cleanCardDisplayText(normalized.replace(/_/g, ' ')) || normalized;
  }
}

export function formatEscalationExpiry(
  expiresAt: string | null | undefined,
  nowMs: number = Date.now(),
): { text: string; expired: boolean } | null {
  if (!expiresAt || typeof expiresAt !== 'string') return null;
  const expiresMs = Date.parse(expiresAt);
  if (!Number.isFinite(expiresMs)) return null;
  const diffMs = expiresMs - nowMs;
  if (diffMs <= 0) {
    return { text: t('loopx.stewardCard.escalation.expired'), expired: true };
  }
  if (diffMs <= 90 * 60_000) {
    const mins = Math.max(1, Math.ceil(diffMs / 60_000));
    return { text: t('loopx.stewardCard.escalation.validMinutes', mins), expired: false };
  }
  const ts = formatProposalTimestamp(expiresAt, new Date(nowMs));
  return ts ? { text: t('loopx.stewardCard.escalation.expiresAt', ts), expired: false } : null;
}

export function classifyEscalationDecisionError(err: unknown): EscalationDecisionErrorInfo {
  const status = err instanceof ApiError ? err.status : 0;
  const details = err instanceof ApiError ? err.details : undefined;
  const rawMessage = err instanceof Error ? err.message : typeof err === 'string' ? err : '';
  const proposalStatus =
    details && typeof details.proposal === 'object' && details.proposal !== null && 'status' in details.proposal
      ? String((details.proposal as { status?: unknown }).status ?? '')
      : '';
  const codeTokens = [
    rawMessage,
    typeof details?.error === 'string' ? details.error : '',
    typeof details?.code === 'string' ? details.code : '',
    typeof details?.reason === 'string' ? details.reason : '',
    proposalStatus,
  ]
    .filter(Boolean)
    .join(' ');

  if (/escalation_expired/i.test(codeTokens) || (status === 409 && /\bexpired\b/i.test(codeTokens))) {
    return {
      kind: 'expired',
      message: t('loopx.stewardCard.escalation.errExpired'),
      disableActions: true,
    };
  }
  if (
    /escalation_already_decided|already_decided|already_handled/i.test(codeTokens) ||
    status === 409
  ) {
    return {
      kind: 'already_decided',
      message: t('loopx.stewardCard.escalation.errAlreadyDecided'),
      disableActions: true,
    };
  }
  if (/escalation_dispatch_failed/i.test(codeTokens)) {
    const dispatchDetail =
      typeof details?.errorMessage === 'string' && details.errorMessage.trim()
        ? details.errorMessage.trim()
        : '';
    return {
      kind: 'dispatch_failed',
      message: t('loopx.stewardCard.escalation.errDispatchFailed', dispatchDetail),
      disableActions: true,
    };
  }
  if (/escalation_not_found/i.test(codeTokens) || status === 404) {
    return {
      kind: 'not_found',
      message: t('loopx.stewardCard.escalation.errNotFound'),
      disableActions: true,
    };
  }
  return {
    kind: 'network',
    message: t('loopx.stewardCard.escalation.errNetwork', rawMessage.trim()),
    disableActions: false,
  };
}

export function EscalationReceiptBar({
  receipt,
  onOpenThread,
  onDismiss,
}: {
  receipt: EscalationResolvedReceipt;
  onOpenThread?: (threadId: string) => void;
  onDismiss?: (proposalId: string) => void;
}) {
  const isApproved = receipt.decision === 'approve';
  return (
    <div
      className={`steward-escalation-retained-receipt${isApproved ? ' is-approved' : ' is-rejected'}`}
      data-testid="escalation-approved-receipt"
      data-proposal-id={receipt.proposalId}
      data-escalation-receipt={isApproved ? 'approved' : 'rejected'}
      role="status"
    >
      <div className="steward-escalation-retained-body">
        <span className="steward-escalation-receipt-status">
          {isApproved
            ? t('loopx.stewardCard.escalation.approvedReceipt')
            : t('loopx.stewardCard.escalation.rejectedReceipt')}
        </span>
        {receipt.title && (
          <span className="steward-escalation-retained-title">
            {redactRawPathsInText(cleanCardDisplayText(receipt.title))}
          </span>
        )}
      </div>
      <div className="steward-escalation-retained-actions">
        {isApproved && receipt.threadId && onOpenThread && (
          <button
            type="button"
            className="steward-card-btn is-primary is-ink"
            data-escalation-open-thread={receipt.threadId}
            onClick={() => onOpenThread(receipt.threadId!)}
          >
            {t('loopx.stewardCard.escalation.openDispatchedSession')}
          </button>
        )}
        {onDismiss && (
          <button
            type="button"
            className="steward-escalation-dismiss-btn"
            data-escalation-dismiss-receipt={receipt.proposalId}
            aria-label={t('loopx.stewardCard.escalation.dismissReceipt')}
            onClick={() => onDismiss(receipt.proposalId)}
          >
            <IconClose size={14} />
          </button>
        )}
      </div>
    </div>
  );
}

export interface EscalationApprovalCardProps {
  card: EscalationApprovalCardData;
  api?: Api;
  onChanged: () => void;
  onOpenThread?: (threadId: string) => void;
  onResolved?: (receipt: EscalationResolvedReceipt) => void;
  nowMs?: number;
}

export function EscalationApprovalCard({
  card,
  api,
  onChanged,
  onOpenThread,
  onResolved,
  nowMs,
}: EscalationApprovalCardProps) {
  const [busy, setBusy] = useState<'approve' | 'reject' | null>(null);
  const [pathOpen, setPathOpen] = useState(false);
  const [objectiveOpen, setObjectiveOpen] = useState(false);
  const [outcome, setOutcome] = useState<EscalationResolvedReceipt | null>(null);
  const [errorInfo, setErrorInfo] = useState<EscalationDecisionErrorInfo | null>(null);
  const inFlightRef = useRef(false);

  useEffect(() => {
    setBusy(null);
    setPathOpen(false);
    setObjectiveOpen(false);
    setOutcome(null);
    setErrorInfo(null);
    inFlightRef.current = false;
  }, [card.proposalId]);

  const expiry = formatEscalationExpiry(card.expiresAt, nowMs);
  const shortTargetCwd = formatScopeFolderTail(card.requestedCwd) || card.requestedCwd;
  const trimmedTargetCwd = card.requestedCwd.trim();
  const trimmedGoalWorkspace = (card.goalWorkspace ?? '').trim();
  const showSourceWorkspace = Boolean(trimmedGoalWorkspace && trimmedGoalWorkspace !== trimmedTargetCwd);
  const shortGoalWorkspace = showSourceWorkspace
    ? formatScopeFolderTail(trimmedGoalWorkspace) || trimmedGoalWorkspace
    : '';
  const hasExpandablePath =
    trimmedTargetCwd !== shortTargetCwd ||
    (showSourceWorkspace && trimmedGoalWorkspace !== shortGoalWorkspace);
  const permissionLabel = formatEscalationPermissionMode(card.requestedPermissionMode);
  const displayTitle = redactRawPathsInText(cleanCardDisplayText(card.title)) || card.title;
  const impactText = card.impactSummary ? cleanCardDisplayText(card.impactSummary) : '';
  const executorLabel = [card.agent, card.model].filter((part): part is string => Boolean(part && part.trim())).join(' · ');
  const badgeTone = card.reason === 'permission_escalation' ? 'is-danger' : 'is-warn';
  const actionsDisabled =
    busy !== null ||
    !api?.stewardDecideEscalation ||
    Boolean(errorInfo?.disableActions);

  const submitDecision = async (decision: 'approve' | 'reject') => {
    if (inFlightRef.current || !api?.stewardDecideEscalation || outcome) return;
    inFlightRef.current = true;
    setBusy(decision);
    setErrorInfo(null);
    try {
      const result = await api.stewardDecideEscalation(card.proposalId, decision);
      const dispatchedThreadId =
        decision === 'approve'
          ? (result?.threadId ?? result?.task?.threadId ?? result?.proposal?.dispatchedThreadId ?? null)
          : null;
      const receipt: EscalationResolvedReceipt = {
        proposalId: card.proposalId,
        title: card.title,
        decision,
        threadId: dispatchedThreadId,
      };
      setOutcome(receipt);
      onResolved?.(receipt);
      onChanged();
    } catch (err) {
      setErrorInfo(classifyEscalationDecisionError(err));
    } finally {
      inFlightRef.current = false;
      setBusy(null);
    }
  };

  return (
    <section
      className={`steward-card is-escalation${outcome ? ` is-resolved-${outcome.decision}` : ''}${errorInfo?.disableActions ? ' is-conflict' : ''}`}
      data-card-kind="escalation_approval"
      data-proposal-id={card.proposalId}
      data-escalation-reason={card.reason}
      data-escalation-state={outcome ? (outcome.decision === 'approve' ? 'approved' : 'rejected') : errorInfo ? errorInfo.kind : 'pending'}
    >
      <div className="steward-card-head">
        <span className={`steward-card-badge ${badgeTone}`} data-escalation-badge="true">
          {escalationReasonLabel(card.reason)}
        </span>
        {expiry && (
          <span
            className={`steward-card-provenance steward-escalation-expiry${expiry.expired ? ' is-expired' : ''}`}
            data-escalation-expiry="true"
            data-escalation-expired={expiry.expired ? 'true' : 'false'}
            title={card.expiresAt}
          >
            {expiry.text}
          </span>
        )}
      </div>

      <div className="steward-card-title">{displayTitle}</div>

      <dl className="steward-escalation-facts" data-escalation-facts="true">
        <div className="steward-escalation-fact">
          <dt>{t('loopx.stewardCard.escalation.targetCwd')}</dt>
          <dd className="steward-escalation-path-dd">
            <span
              className="steward-escalation-path-short"
              title={card.requestedCwd}
              data-escalation-target-short="true"
            >
              {shortTargetCwd}
            </span>
            {hasExpandablePath && (
              <button
                type="button"
                className="steward-escalation-path-toggle"
                data-escalation-path-toggle="true"
                aria-expanded={pathOpen}
                onClick={() => setPathOpen((prev) => !prev)}
              >
                {pathOpen
                  ? t('loopx.stewardCard.escalation.hideFullPath')
                  : t('loopx.stewardCard.escalation.showFullPath')}
              </button>
            )}
          </dd>
        </div>
        {showSourceWorkspace && (
          <div className="steward-escalation-fact">
            <dt>{t('loopx.stewardCard.escalation.sourceWorkspace')}</dt>
            <dd>
              <span
                className="steward-escalation-path-short is-muted"
                title={card.goalWorkspace}
                data-escalation-source-short="true"
              >
                {shortGoalWorkspace}
              </span>
            </dd>
          </div>
        )}
        {permissionLabel && (
          <div className="steward-escalation-fact">
            <dt>{t('loopx.stewardCard.escalation.requestedPermission')}</dt>
            <dd>
              <span className="steward-escalation-perm-val" data-escalation-permission="true">
                {permissionLabel}
              </span>
            </dd>
          </div>
        )}
      </dl>

      {pathOpen && (
        <div className="steward-escalation-full-path" data-escalation-full-path="true">
          <div className="steward-escalation-full-path-line">
            <span className="steward-escalation-full-path-key">
              {t('loopx.stewardCard.escalation.targetCwd')}
            </span>
            <code data-escalation-requested-cwd="true">{card.requestedCwd}</code>
          </div>
          {showSourceWorkspace && (
            <div className="steward-escalation-full-path-line">
              <span className="steward-escalation-full-path-key">
                {t('loopx.stewardCard.escalation.sourceWorkspace')}
              </span>
              <code data-escalation-goal-workspace="true">{card.goalWorkspace}</code>
            </div>
          )}
        </div>
      )}

      {impactText && (
        <div className="steward-escalation-impact" role="note" data-escalation-impact="true">
          <span className="steward-escalation-impact-icon" aria-hidden="true">!</span>
          <span className="steward-escalation-impact-text">
            <strong className="steward-escalation-impact-label">
              {t('loopx.stewardCard.escalation.impactLabel')}
            </strong>
            {impactText}
          </span>
        </div>
      )}

      {card.objective && (
        <details
          className="steward-card-original steward-escalation-objective"
          data-escalation-objective-disclosure="true"
          open={objectiveOpen}
        >
          <summary
            className="steward-card-original-toggle"
            data-escalation-objective-toggle="true"
            onClick={(ev) => {
              ev?.preventDefault?.();
              setObjectiveOpen((prev) => !prev);
            }}
          >
            <span className="steward-escalation-caret" aria-hidden="true">
              {objectiveOpen ? '▾' : '▸'}
            </span>
            <span>{t('loopx.stewardCard.escalation.viewObjective')}</span>
          </summary>
          {objectiveOpen && (
            <div className="steward-escalation-objective-body" data-escalation-objective-body="true">
              {executorLabel && (
                <div className="steward-escalation-executor-meta">
                  {t('loopx.stewardCard.escalation.executorMeta', executorLabel)}
                </div>
              )}
              <pre className="steward-card-original-text">{card.objective}</pre>
            </div>
          )}
        </details>
      )}

      {errorInfo && (
        <div className="steward-escalation-error-row" role="alert" data-escalation-error={errorInfo.kind}>
          <p className="steward-card-err">{errorInfo.message}</p>
        </div>
      )}

      {outcome ? (
        <div
          className={`steward-escalation-receipt${outcome.decision === 'approve' ? ' is-approved' : ' is-rejected'}`}
          role="status"
          data-escalation-receipt={outcome.decision === 'approve' ? 'approved' : 'rejected'}
        >
          <span className="steward-escalation-receipt-status">
            {outcome.decision === 'approve'
              ? t('loopx.stewardCard.escalation.approvedReceipt')
              : t('loopx.stewardCard.escalation.rejectedReceipt')}
          </span>
          {outcome.decision === 'approve' && outcome.threadId && onOpenThread && (
            <button
              type="button"
              className="steward-card-btn is-primary is-ink"
              data-escalation-open-thread={outcome.threadId}
              onClick={() => onOpenThread(outcome.threadId!)}
            >
              {t('loopx.stewardCard.escalation.openDispatchedSession')}
            </button>
          )}
        </div>
      ) : (
        <div className="steward-card-actions">
          <button
            type="button"
            className="steward-card-btn is-primary is-ink"
            data-escalation-action="approve"
            aria-busy={busy === 'approve'}
            disabled={actionsDisabled}
            onClick={() => void submitDecision('approve')}
          >
            {busy === 'approve'
              ? t('loopx.stewardCard.escalation.approving')
              : t('loopx.stewardCard.escalation.approve')}
          </button>
          <button
            type="button"
            className="steward-card-btn"
            data-escalation-action="reject"
            aria-busy={busy === 'reject'}
            disabled={actionsDisabled}
            onClick={() => void submitDecision('reject')}
          >
            {busy === 'reject'
              ? t('loopx.stewardCard.escalation.rejecting')
              : t('loopx.stewardCard.escalation.reject')}
          </button>
          {errorInfo && (
            <button
              type="button"
              className="steward-card-btn"
              data-escalation-refresh="true"
              disabled={busy !== null}
              onClick={() => {
                setErrorInfo(null);
                onChanged();
              }}
            >
              {t('loopx.stewardCard.escalation.refresh')}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

type PlanCard = Extract<StewardInlineCard, { kind: 'plan_approval' }>;
// Both the personal board and the Goal dock decide only from the selected full plan.
export function useStewardPlanDetails(api: Api, card: PlanCard | null, active: boolean,
  refresh: () => void, owner?: { goalId: string; parentThreadId: string }) {
  const [attempt, setAttempt] = useState(0);
  const [conflict, setConflict] = useState<{ key: string; api: Api }>();
  const [response, setResponse] = useState<{ key: string; api: Api; card?: PlanCard; error?: string }>();
  const { goalId, parentThreadId } = card?.detailScope ?? {};
  const id = card?.id, planId = card?.planId, version = card?.detailsDeferred, expectedCount = card?.taskCount;
  const wrongScope = !!(version && owner && (owner.goalId !== goalId || owner.parentThreadId !== parentThreadId));
  // Keying the value (not only aborting the request) prevents reusing a detail for a
  // different selection, version or owner in the render before effect cleanup runs.
  const key = JSON.stringify([id, planId, version, card?.detailVersion, expectedCount, goalId, parentThreadId, attempt]);
  const stale = conflict?.key === key && conflict.api === api;
  useEffect(() => {
    if (!active || !version || !planId || wrongScope || stale) return;
    const ctrl = new AbortController();
    setResponse(undefined);
    api.stewardApprovalPlan(planId, { goalId, parentThreadId }, ctrl.signal).then(
      result => {
        if (ctrl.signal.aborted) return;
        if (result.kind !== 'plan_approval' || result.id !== id || result.planId !== planId ||
            result.detailsDeferred || !result.tasks?.length || result.detailVersion !== version ||
            (result.detailScope?.goalId ?? null) !== (goalId ?? null) || (result.detailScope?.parentThreadId ?? null) !== (parentThreadId ?? null) ||
            (expectedCount !== undefined && result.tasks.length !== expectedCount)) {
          setResponse({ key, api, error: t('loopx.returns.stale') }); return;
        }
        setResponse({ key, api, card: result });
      },
      e => { if (!ctrl.signal.aborted) setResponse({ key, api, error:
        e instanceof ApiError && e.status === 404 && e.message === 'pending_plan_not_found'
          ? t('loopx.returns.stale') : e instanceof Error ? e.message : String(e) }); },
    );
    return () => ctrl.abort();
  }, [active, api, id, planId, version, expectedCount, goalId, parentThreadId, wrongScope, key, stale]);
  const current = active && !wrongScope && response?.key === key && response.api === api ? response : null;
  const ready = stale ? null : !version ? card : current?.card;
  const decide = useCallback(async (decision: 'approve' | 'reject') => {
    if (!ready) return false;
    try {
      if (decision === 'approve') await api.stewardApprovePlan(ready.planId, ready.detailVersion);
      else await api.stewardRejectPlan(ready.planId, undefined, ready.detailVersion);
      return true;
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 409 && err.message === 'pending_plan_changed')) throw err;
      // Both callers refresh the summary after this action. Keep the old
      // controls unavailable even if that refresh fails. Never repeat the POST.
      setConflict({ key, api });
      return false;
    }
  }, [api, key, ready]);
  return { ready, decide, error: wrongScope || stale ? t('loopx.returns.stale') : current?.error,
    retry: stale ? refresh : () => setAttempt(n => n + 1) };
}

function PlanApproval({ card, api, paged, disabled, err, runAction, refresh }: {
  card: PlanCard; api: Api; paged: boolean; disabled: boolean; err?: string;
  refresh: () => void;
  runAction: (id: string, fn: () => Promise<unknown>) => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const active = Boolean(card.detailsDeferred && (paged || open));
  const { ready, decide, error: readError, retry } = useStewardPlanDetails(api, card, active, refresh);
  const display = ready ?? card;
  return (
    <section className="steward-card is-plan" data-card-kind="plan_approval">
      <div className="steward-card-head">
        <span className="steward-card-badge is-warn">{t('loopx.stewardCard.planGate')}</span>
        {display.ownerSteps.map((s) => (
          <span key={s} className="steward-card-chip">{ownerStepLabel(s)}</span>
        ))}
      </div>
      <div className="steward-card-title">{display.title}</div>
      {ready ? <ul className="steward-card-list">
        {ready.tasks.map((task) => (
          <li key={task.taskId} style={{ whiteSpace: 'pre-wrap' }}>{planTaskSummary(task)}</li>
        ))}
      </ul> : <div className="steward-card-actions">
        {readError ? <p className="steward-card-err" role="alert">{readError}</p> : null}
        {active && !readError ? <span role="status">{t('common.loading')}</span> :
          <button type="button" className="steward-card-btn" onClick={() => { setOpen(true); retry(); }}>
            {t(readError ? 'common.retry' : 'loopx.goalsPage.openDetail')}
          </button>}
      </div>}
      {err && <p className="steward-card-err" role="alert">{err}</p>}
      {ready && <div className="steward-card-actions">
        <button
          type="button"
          className="steward-card-btn is-primary"
          disabled={disabled}
          onClick={() => void runAction(card.id, () => decide('approve'))}
        >
          {t('loopx.stewardCard.approve')}
        </button>
        <button
          type="button"
          className="steward-card-btn"
          disabled={disabled}
          onClick={() => void runAction(card.id, () => decide('reject'))}
        >
          {t('loopx.stewardCard.reject')}
        </button>
      </div>}
    </section>
  );
}

export function StewardInlineCards({
  cards,
  api,
  token,
  compact = false,
  paged = false,
  onChanged,
  onOpenGoal,
  onOpenThread,
  onEscalationResolved,
}: {
  cards: StewardInlineCard[];
  api?: Api;
  token?: string;
  compact?: boolean;
  paged?: boolean;
  onChanged: () => void;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  onEscalationResolved?: (receipt: EscalationResolvedReceipt) => void;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [cardError, setCardError] = useState<Record<string, string>>({});
  const [freeTextMap, setFreeTextMap] = useState<Record<string, string>>({});
  const [openReplyMap, setOpenReplyMap] = useState<Record<string, boolean>>({});
  const [openOriginalMap, setOpenOriginalMap] = useState<Record<string, boolean>>({});
  const [reloginByCard, setReloginByCard] = useState<Record<string, AgentLogin>>({});
  const [terminalLoginByCard, setTerminalLoginByCard] = useState<Record<string, boolean>>({});
  const [pageIndex, setPageIndex] = useState(0);

  useEffect(() => {
    setPageIndex((cur) => (cards.length === 0 ? 0 : Math.min(cur, cards.length - 1)));
  }, [cards.length]);

  if (!cards.length) return null;
  if (!api && !cards.some((c) => c.kind === 'core_action_proposal' || c.kind === 'escalation_approval')) return null;

  const showPager = paged && cards.length > 1;
  const activePageIndex = showPager ? Math.min(pageIndex, cards.length - 1) : 0;
  const visibleCards = showPager ? [cards[activePageIndex]!] : cards;

  const runAction = async (cardId: string, fn: () => Promise<unknown>) => {
    setBusyId(cardId);
    setCardError((prev) => {
      const next = { ...prev };
      delete next[cardId];
      return next;
    });
    try {
      await fn();
      onChanged();
    } catch (err) {
      setCardError((prev) => ({
        ...prev,
        [cardId]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      setBusyId((cur) => (cur === cardId ? null : cur));
    }
  };

  return (
    <div
      className={`steward-inline-cards${compact ? ' is-compact' : ''}${showPager ? ' is-paged' : ''}`}
      aria-label={t('loopx.needsYou')}
    >
      {showPager && (
        <div
          className="steward-decision-pager"
          data-testid="steward-decision-pager"
          role="group"
          aria-label={t('loopx.stewardBoard.pagerLabel', activePageIndex + 1, cards.length)}
        >
          <span
            className="steward-decision-pager-label"
            data-pager-position={`${activePageIndex + 1}/${cards.length}`}
          >
            {t('loopx.stewardBoard.pagerLabel', activePageIndex + 1, cards.length)}
          </span>
          <div className="steward-decision-pager-nav">
            <button
              type="button"
              className="steward-decision-pager-btn"
              data-pager-action="prev"
              aria-label={t('loopx.stewardBoard.pagerPrev')}
              disabled={activePageIndex <= 0}
              onClick={() => setPageIndex((cur) => Math.max(0, Math.min(cur, cards.length - 1) - 1))}
            >
              ‹
            </button>
            <span className="steward-decision-pager-fraction" aria-hidden="true">
              {activePageIndex + 1}/{cards.length}
            </span>
            <button
              type="button"
              className="steward-decision-pager-btn"
              data-pager-action="next"
              aria-label={t('loopx.stewardBoard.pagerNext')}
              disabled={activePageIndex >= cards.length - 1}
              onClick={() => setPageIndex((cur) => Math.min(cards.length - 1, Math.max(0, cur) + 1))}
            >
              ›
            </button>
          </div>
        </div>
      )}
      {visibleCards.map((card) => {
        if (card.kind === 'core_action_proposal') {
          return (
            <CoreActionProposalCard
              key={card.id}
              proposal={cardToCoreProposal(card)}
              token={token}
              onChanged={onChanged}
              onOpenGoal={onOpenGoal}
              onDismiss={api?.stewardDismissCoreAction ? (pid) => api.stewardDismissCoreAction!(pid) : undefined}
            />
          );
        }
        if (card.kind === 'escalation_approval') {
          return (
            <EscalationApprovalCard
              key={card.id}
              card={card}
              api={api}
              onChanged={onChanged}
              onOpenThread={onOpenThread}
              onResolved={onEscalationResolved}
            />
          );
        }
        if (!api) return null;
        const disabled = busyId === card.id;
        const err = cardError[card.id];
        if (card.kind === 'plan_approval') {
          return <PlanApproval key={JSON.stringify([card.id, card.planId, card.detailScope?.goalId, card.detailScope?.parentThreadId])} card={card} api={api} paged={paged}
            disabled={disabled} err={err} runAction={runAction} refresh={onChanged} />;
        }

        if (card.kind === 'thread_approval') {
          return (
            <section key={card.id} className="steward-card is-approval" data-card-kind="thread_approval">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.approvalGate')}</span>
                <span className="steward-card-source">{redactRawPathsInText(card.threadTitle)}</span>
              </div>
              <div className="steward-card-title">{redactRawPathsInText(cleanCardDisplayText(card.title))}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.options.map((opt) => (
                  <button
                    key={opt.optionId}
                    type="button"
                    className={`steward-card-btn${opt.kind.startsWith('allow') ? ' is-primary' : ''}`}
                    disabled={disabled}
                    onClick={() => void runAction(card.id, () => api.decide(card.approvalId, { optionId: opt.optionId }))}
                  >
                    {opt.name}
                  </button>
                ))}
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'thread_input') {
          const questions = normalizeUserQuestions(card.questions, true);
          const firstQuestion = questions[0];
          const singleQuestion = questions.length === 1 && firstQuestion && !firstQuestion.multiple;
          const draftKey = `${card.inputId}:${firstQuestion?.id ?? ''}`;
          const replyOpen = Boolean(openReplyMap[draftKey]);
          return (
            <section key={card.id} className="steward-card is-question" data-card-kind="thread_input">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.questionGate')}</span>
                <span className="steward-card-source">{redactRawPathsInText(card.threadTitle)}</span>
              </div>
              <div className="steward-card-title">{formatQuestionPreview(firstQuestion?.question ?? card.title)}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {singleQuestion && firstQuestion.options.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    className="steward-card-btn"
                    disabled={disabled}
                    onClick={() =>
                      void runAction(card.id, () =>
                        api.answerInput(card.inputId, { answers: { [firstQuestion.id]: [opt.value] } }),
                      )
                    }
                  >
                    {opt.label}
                  </button>
                ))}
                {singleQuestion && firstQuestion.freeText && !replyOpen && (
                  <button
                    type="button"
                    className="steward-card-btn"
                    data-reply-toggle="true"
                    aria-expanded={false}
                    disabled={disabled}
                    onClick={() => setOpenReplyMap((prev) => ({ ...prev, [draftKey]: true }))}
                  >
                    {t('loopx.stewardCard.replyTrigger')}
                  </button>
                )}
                {singleQuestion && firstQuestion.freeText && replyOpen && (
                  <form
                    className="steward-card-inline-reply"
                    onSubmit={(ev) => {
                      ev.preventDefault();
                      const val = (freeTextMap[draftKey] ?? '').trim();
                      if (!val) return;
                      void runAction(card.id, async () => {
                        await api.answerInput(card.inputId, { answers: { [firstQuestion.customFieldId ?? firstQuestion.id]: [val] } });
                        setFreeTextMap((prev) => ({ ...prev, [draftKey]: '' }));
                        setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }));
                      });
                    }}
                  >
                    <input
                      type="text"
                      autoFocus
                      value={freeTextMap[draftKey] ?? ''}
                      onChange={(ev) => setFreeTextMap((prev) => ({ ...prev, [draftKey]: ev.target.value }))}
                      onKeyDown={(ev) => {
                        if (ev.key === 'Escape') {
                          ev.preventDefault();
                          ev.stopPropagation();
                          setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }));
                        }
                      }}
                      placeholder={t('loopx.stewardCard.replyPlaceholder')}
                      aria-label={t('loopx.stewardCard.replyPlaceholder')}
                      disabled={disabled}
                    />
                    <button type="submit" className="steward-card-btn is-primary" disabled={disabled}>
                      {t('loopx.stewardCard.reply')}
                    </button>
                    <button
                      type="button"
                      className="steward-card-btn"
                      disabled={disabled}
                      onClick={() => setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }))}
                    >
                      {t('loopx.stewardCard.cancel')}
                    </button>
                  </form>
                )}
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'concern_report') {
          return (
            <section key={card.id} className="steward-card is-receipt" data-card-kind="concern_report">
              <div className="steward-card-head">
                <span className="steward-card-badge is-ok">{t('loopx.stewardCard.concernReceipt')}</span>
              </div>
              <div className="steward-card-title">{card.title}</div>
              <p className="steward-card-body">{card.reportText}</p>
              {card.reportEvidence && <p className="steward-card-meta">{card.reportEvidence}</p>}
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                <button
                  type="button"
                  className="steward-card-btn is-primary"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardAckConcern(card.concernId))}
                >
                  {t('loopx.stewardCard.ack')}
                </button>
                {card.targetThreadId && onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.targetThreadId!)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'followup_due') {
          return (
            <section key={card.id} className="steward-card is-followup" data-card-kind="followup_due">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.followupDue')}</span>
              </div>
              <div className="steward-card-title">{card.prompt}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                <button
                  type="button"
                  className="steward-card-btn is-primary"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardAckFollowup(card.followupId, card.dueAt))}
                >
                  {t('loopx.stewardCard.ack')}
                </button>
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardCancelFollowup(card.followupId))}
                >
                  {t('loopx.stewardCard.cancel')}
                </button>
              </div>
            </section>
          );
        }

        if (card.kind === 'free_text_question') {
          const draftKey = `ftq:${card.threadId}`;
          const replyOpen = Boolean(openReplyMap[draftKey]);
          const originalOpen = Boolean(openOriginalMap[card.id]);
          const previewText = formatFreeTextQuestionTitle(card);
          return (
            <section key={card.id} className="steward-card is-question" data-card-kind="free_text_question">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.verifiedQuestion')}</span>
                <span className="steward-card-source">{redactRawPathsInText(card.threadTitle)}</span>
              </div>
              <div className="steward-card-title">{previewText}</div>
              <details
                className="steward-card-original"
                data-original-disclosure="true"
                open={originalOpen}
              >
                <summary
                  className="steward-card-original-toggle"
                  onClick={(ev) => {
                    ev.preventDefault();
                    setOpenOriginalMap((prev) => ({ ...prev, [card.id]: !prev[card.id] }));
                  }}
                >
                  {t('loopx.stewardCard.viewOriginal')}
                </summary>
                {originalOpen && (
                  <pre className="steward-card-original-text">{card.question}</pre>
                )}
              </details>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.options.map((opt) => (
                  <button
                    key={opt}
                    type="button"
                    className="steward-card-btn"
                    disabled={disabled}
                    onClick={() => void runAction(card.id, () => api.stewardAnswerFreeTextQuestion(card.threadId, opt))}
                  >
                    {formatQuestionPreview(opt) || cleanCardDisplayText(opt)}
                  </button>
                ))}
                {!replyOpen && (
                  <button
                    type="button"
                    className="steward-card-btn"
                    data-reply-toggle="true"
                    aria-expanded={false}
                    disabled={disabled}
                    onClick={() => setOpenReplyMap((prev) => ({ ...prev, [draftKey]: true }))}
                  >
                    {t('loopx.stewardCard.replyTrigger')}
                  </button>
                )}
                {replyOpen && (
                  <form
                    className="steward-card-inline-reply"
                    onSubmit={(ev) => {
                      ev.preventDefault();
                      const val = (freeTextMap[draftKey] ?? '').trim();
                      if (!val) return;
                      void runAction(card.id, async () => {
                        await api.stewardAnswerFreeTextQuestion(card.threadId, val);
                        setFreeTextMap((prev) => ({ ...prev, [draftKey]: '' }));
                        setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }));
                      });
                    }}
                  >
                    <input
                      type="text"
                      autoFocus
                      value={freeTextMap[draftKey] ?? ''}
                      onChange={(ev) => setFreeTextMap((prev) => ({ ...prev, [draftKey]: ev.target.value }))}
                      onKeyDown={(ev) => {
                        if (ev.key === 'Escape') {
                          ev.preventDefault();
                          ev.stopPropagation();
                          setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }));
                        }
                      }}
                      placeholder={t('loopx.stewardCard.replyPlaceholder')}
                      aria-label={t('loopx.stewardCard.replyPlaceholder')}
                      disabled={disabled}
                    />
                    <button type="submit" className="steward-card-btn is-primary" disabled={disabled}>
                      {t('loopx.stewardCard.reply')}
                    </button>
                    <button
                      type="button"
                      className="steward-card-btn"
                      disabled={disabled}
                      onClick={() => setOpenReplyMap((prev) => ({ ...prev, [draftKey]: false }))}
                    >
                      {t('loopx.stewardCard.cancel')}
                    </button>
                  </form>
                )}
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardDismissFreeTextQuestion(card.threadId))}
                >
                  {t('loopx.stewardCard.dismiss')}
                </button>
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'supervision_alert') {
          const refreshOnStaleAlert = (error: unknown): never => {
            // A lost response or newer turn can leave a card visible after its alert was cleared or replaced.
            if (error instanceof ApiError && (error.status === 404 || error.status === 409)) onChanged();
            throw error;
          };
          const dismissAlert = async (resumeAuthFence = false) => {
            try {
              await api.stewardDismissAlert(card.threadId, {
                expectedAlertId: card.id,
                ...(resumeAuthFence ? { resumeAuthFence: true } : {}),
              });
            } catch (error) {
              refreshOnStaleAlert(error);
            }
          };
          const stopAlert = async () => {
            try {
              await api.stewardInterruptAgent(card.threadId, card.id);
            } catch (error) {
              refreshOnStaleAlert(error);
            }
            await dismissAlert();
          };
          const isAuthExpired = card.alertKind === 'auth_expired';
          const canWizardRelogin = Boolean(
            isAuthExpired && card.agentId && card.reloginMode === 'wizard' && typeof api.startAgentLogin === 'function',
          );
          const canTerminalRelogin = Boolean(
            isAuthExpired && card.agentId && card.reloginMode === 'terminal' && typeof api.loginAgentTerminal === 'function',
          );
          const activeWizardLogin = reloginByCard[card.id] ?? null;
          const terminalStarted = Boolean(terminalLoginByCard[card.id]);
          const badgeLabel =
            card.alertKind === 'no_progress'
              ? t('loopx.stewardCard.noProgress')
              : card.alertKind === 'auth_expired'
                ? t('loopx.stewardCard.authExpired')
                : card.alertKind === 'usage_limit'
                  ? t('loopx.stewardCard.usageLimit')
                  : t('loopx.stewardCard.supervisionAlert');
          return (
            <section
              key={card.id}
              className="steward-card is-plan"
              data-card-kind="supervision_alert"
              data-alert-kind={card.alertKind}
            >
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{badgeLabel}</span>
                <span className="steward-card-source">{redactRawPathsInText(card.threadTitle)}</span>
              </div>
              <div className="steward-card-title">{redactRawPathsInText(cleanCardDisplayText(card.summary))}</div>
              {card.detail && <p className="steward-card-meta">{redactRawPathsInText(cleanCardDisplayText(card.detail))}</p>}
              {terminalStarted && (
                <p className="steward-card-meta" role="status" data-testid="supervision-alert-relogin-terminal-hint">
                  {t('loopx.stewardCard.reloginTerminalHint')}
                </p>
              )}
              {activeWizardLogin && card.agentId && (
                <AgentLoginPanel
                  key={activeWizardLogin.id}
                  api={api}
                  agent={{ id: card.agentId, label: card.agentLabel || card.agentId }}
                  initial={activeWizardLogin}
                  onState={(next) => setReloginByCard((prev) => ({ ...prev, [card.id]: next }))}
                  onReload={() => {}}
                  onSuccess={() =>
                    void runAction(card.id, async () => {
                      await dismissAlert(true);
                      setReloginByCard((prev) => {
                        const next = { ...prev };
                        delete next[card.id];
                        return next;
                      });
                    })
                  }
                  onCollapse={() =>
                    setReloginByCard((prev) => {
                      const next = { ...prev };
                      delete next[card.id];
                      return next;
                    })
                  }
                  onDismiss={() =>
                    setReloginByCard((prev) => {
                      const next = { ...prev };
                      delete next[card.id];
                      return next;
                    })
                  }
                />
              )}
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.alertKind === 'no_progress' && (
                  <button
                    type="button"
                    className="steward-card-btn is-primary"
                    disabled={disabled}
                    onClick={() => void runAction(card.id, stopAlert)}
                  >
                    {t('loopx.stewardCard.stop')}
                  </button>
                )}
                {canWizardRelogin && !activeWizardLogin && card.agentId && (
                  <button
                    type="button"
                    className="steward-card-btn is-primary"
                    data-testid="supervision-alert-relogin-btn"
                    disabled={disabled}
                    onClick={() =>
                      void (async () => {
                        setBusyId(card.id);
                        setCardError((prev) => {
                          const next = { ...prev };
                          delete next[card.id];
                          return next;
                        });
                        try {
                          const login = await api.startAgentLogin(card.agentId!);
                          setReloginByCard((prev) => ({ ...prev, [card.id]: login }));
                        } catch (e) {
                          setCardError((prev) => ({ ...prev, [card.id]: e instanceof Error ? e.message : String(e) }));
                        } finally {
                          setBusyId(null);
                        }
                      })()
                    }
                  >
                    {t('loopx.stewardCard.relogin')}
                  </button>
                )}
                {canTerminalRelogin && !terminalStarted && card.agentId && (
                  <button
                    type="button"
                    className="steward-card-btn is-primary"
                    data-testid="supervision-alert-relogin-btn"
                    disabled={disabled}
                    onClick={() =>
                      void (async () => {
                        setBusyId(card.id);
                        setCardError((prev) => {
                          const next = { ...prev };
                          delete next[card.id];
                          return next;
                        });
                        try {
                          await api.loginAgentTerminal(card.agentId!);
                          setTerminalLoginByCard((prev) => ({ ...prev, [card.id]: true }));
                        } catch (e) {
                          setCardError((prev) => ({ ...prev, [card.id]: e instanceof Error ? e.message : String(e) }));
                        } finally {
                          setBusyId(null);
                        }
                      })()
                    }
                  >
                    {t('loopx.stewardCard.relogin')}
                  </button>
                )}
                {canTerminalRelogin && terminalStarted && (
                  <button
                    type="button"
                    className="steward-card-btn is-primary"
                    data-testid="supervision-alert-relogin-resume-btn"
                    disabled={disabled}
                    onClick={() =>
                      void runAction(card.id, async () => {
                        await dismissAlert(true);
                        setTerminalLoginByCard((prev) => {
                          const next = { ...prev };
                          delete next[card.id];
                          return next;
                        });
                      })
                    }
                  >
                    {t('loopx.stewardCard.reloginDoneResume')}
                  </button>
                )}
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => dismissAlert())}
                >
                  {t('loopx.stewardCard.dismiss')}
                </button>
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        return (
          <section key={card.id} className="steward-card is-plan" data-card-kind="review_escalated">
            <div className="steward-card-head">
              <span className="steward-card-badge is-warn">{t('loopx.stewardCard.reviewEscalated')}</span>
              <span className="steward-card-chip">
                {card.reworkCount}/{card.maxReworkRounds}
              </span>
            </div>
            <div className="steward-card-title">{redactRawPathsInText(cleanCardDisplayText(card.title))}</div>
            <p className="steward-card-body">{redactRawPathsInText(cleanCardDisplayText(card.summary))}</p>
            {card.findings.length > 0 && (
              <ul className="steward-card-list">
                {card.findings.map((f, idx) => (
                  <li key={`${card.taskId}-f-${idx}`}>
                    <strong>{f.criterion}</strong> — {f.detail}
                  </li>
                ))}
              </ul>
            )}
            {err && <p className="steward-card-err" role="alert">{err}</p>}
            <div className="steward-card-actions">
              <button
                type="button"
                className="steward-card-btn is-primary"
                disabled={disabled}
                onClick={() => void runAction(card.id, () => api.stewardReviewTask(card.taskId, { expectedLastTurnId: card.turnId, action: 'accept' }))}
              >
                {t('loopx.stewardCard.acceptReview')}
              </button>
              <button
                type="button"
                className="steward-card-btn"
                disabled={disabled}
                onClick={() => void runAction(card.id, () => api.stewardReviewTask(card.taskId, { expectedLastTurnId: card.turnId, action: 'rework' }))}
              >
                {t('loopx.stewardCard.reworkAgain')}
              </button>
              {card.threadId && onOpenThread && (
                <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId!)}>
                  {t('loopx.stewardCard.openSession')}
                </button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}
