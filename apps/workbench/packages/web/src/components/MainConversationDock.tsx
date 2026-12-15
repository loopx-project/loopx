import { deriveGoalDispatchedAgents, filterDockDispatchedEntries } from '../loopx/goal-dispatch-activity';
import type { LoopxGoal } from '../loopx/status';
import type { ManagerDelegation } from '../loopx/manager';
import type { StoredEvent } from '../timeline';
import { DispatchedAgentList } from './GoalDispatchedAgentsStrip';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  type AgentInfo,
  type Api,
  type StewardInlineCard,
  type Thread,
} from '../api';
import { t } from '../i18n';
import type { CoreActionProposal } from '../loopx/actions';
import {
  cleanCardDisplayText,
  cleanReadableSummary,
  filterMainDockApprovalCards,
  formatScopeFolderTail,
  recordLoopTaskSeen,
  type ClassifiedLoopTask,
  type LoopMatterState,
} from '../loopx/supervision';
import { planTaskSummary, taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import {
  CoreActionProposalCard,
  EscalationApprovalCard,
  EscalationReceiptBar,
  formatEscalationPermissionMode,
  type EscalationApprovalCardData,
  type EscalationResolvedReceipt,
} from './StewardInlineCards';
import { AgentMark, IconChevron, IconClose } from './icons';

export { filterMainDockApprovalCards };

export type MainDockTab = 'approvals' | 'done';
export type MainDockInlinePanel = 'approvals' | 'in_progress' | 'dispatched' | 'unseen_done' | 'done' | null;

export interface MainConversationDockProps {
  api: Api;
  token: string | undefined;
  thread: Thread;
  goalId: string;
  goal?: LoopxGoal | null;
  threadEvents?: readonly StoredEvent[];
  hostSubagents?: readonly import('../loopx/goal-dispatch-activity').DispatchedAgentEntry[];
  localThreads?: readonly Thread[];
  delegations?: readonly ManagerDelegation[];
  coreFailure?: string | null;
  onOpenGoalSteward?: (goalId: string) => void;
  agents: AgentInfo[];
  sharedState: LoopMatterState;
  openTab?: MainDockTab | null;
  onOpenTabChange?: (tab: MainDockTab | null) => void;
  /** Called whenever the active inline panel changes so the conversation stream can avoid duplicating visible task cards. */
  onActivePanelChange?: (panel: MainDockInlinePanel) => void;
  inlineGateIds?: readonly string[];
  onOpenOverview?: () => void;
  onOpenThread: (threadId: string) => void;
  onFocusCurrentThread?: (turnId?: string | null) => void;
  onOpenGoal?: (goalId: string) => void;
  onChanged: () => void;
}

interface ScopedApprovalState {
  busyIds: string[];
  notice: string | null;
  error: string | null;
}

const EMPTY_APPROVAL_STATE: ScopedApprovalState = {
  busyIds: [],
  notice: null,
  error: null,
};

function toCoreActionProposal(
  card: Extract<StewardInlineCard, { kind: 'core_action_proposal' }>,
): CoreActionProposal {
  return {
    proposalId: card.proposalId,
    actionKind: card.actionKind,
    summary: card.summary,
    status: card.status,
    goalId: card.goalId,
    context: card.goalId ? { goal_id: card.goalId } : {},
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

function taskStatusLabel(item: ClassifiedLoopTask): string {
  return t(`mainConv.dock.status.${item.stateKey}`);
}

export function MainConversationDock({
  api,
  token,
  thread,
  goalId,
  goal, threadEvents, hostSubagents, localThreads, delegations, coreFailure, onOpenGoalSteward,
  agents,
  sharedState: state,
  openTab,
  onOpenTabChange: setOpenTab,
  onActivePanelChange,
  inlineGateIds,
  onOpenOverview,
  onOpenThread,
  onFocusCurrentThread,
  onOpenGoal,
  onChanged,
}: MainConversationDockProps) {
  const { scopeKey } = state;
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;

  const { approvalCards, classifiedTasks, reloadNow } = state;

  const [approvalByScope, setApprovalByScope] = useState<Record<string, ScopedApprovalState>>({});
  const currentApproval = approvalByScope[scopeKey] ?? EMPTY_APPROVAL_STATE;
  const approvalBusySet = useMemo(() => new Set(currentApproval.busyIds), [currentApproval.busyIds]);

  const updateApprovalScope = (key: string, updater: (prev: ScopedApprovalState) => ScopedApprovalState) => {
    setApprovalByScope((prev) => ({
      ...prev,
      [key]: updater(prev[key] ?? EMPTY_APPROVAL_STATE),
    }));
  };

  const inProgressTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'in_progress'),
    [classifiedTasks],
  );
  const dockDispatched = useMemo(() => {
    const workbenchTasks = inProgressTasks.map(item => item.task);
    const summary = deriveGoalDispatchedAgents({ goalId, goal, agents, delegations, threadEvents, hostSubagents,
      localThreads: localThreads ?? [thread], workbenchTasks });
    // A fully quiet Goal has no pill. If all live turns already have task rows, only the records remain here.
    return summary.activeCount ? filterDockDispatchedEntries(summary, workbenchTasks) : { ...summary, entries: [] };
  }, [goalId, goal, agents, delegations, threadEvents, hostSubagents, localThreads, thread, inProgressTasks]);
  const showDispatched = dockDispatched.entries.length > 0;
  const dispatchTitle = dockDispatched.activeCount ? t('loopx.dispatch.title') : t('loopx.dispatch.records', dockDispatched.entries.length);
  const openSteward = onOpenGoalSteward ?? onOpenGoal;
  const unseenDoneTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'unseen_done'),
    [classifiedTasks],
  );
  const doneTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'done'),
    [classifiedTasks],
  );

  const runScopedApprovalAction = async (busyKey: string, action: () => Promise<unknown>) => {
    const originScope = scopeKey;
    if ((approvalByScope[originScope]?.busyIds ?? []).includes(busyKey)) return;
    updateApprovalScope(originScope, (prev) => ({
      ...prev,
      error: null,
      notice: null,
      busyIds: prev.busyIds.includes(busyKey) ? prev.busyIds : [...prev.busyIds, busyKey],
    }));
    try {
      await action();
      if (scopeRef.current === originScope) reloadNow();
      else onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        updateApprovalScope(originScope, (prev) => ({
          ...prev,
          notice: t('mainConv.dock.alreadyHandled'),
        }));
        if (scopeRef.current === originScope) reloadNow();
        else onChanged();
      } else {
        const message = err instanceof Error ? err.message : String(err);
        updateApprovalScope(originScope, (prev) => ({ ...prev, error: message }));
      }
    } finally {
      updateApprovalScope(originScope, (prev) => ({
        ...prev,
        busyIds: prev.busyIds.filter((id) => id !== busyKey),
      }));
    }
  };

  // Child task dock state (multi-option list, detail drill-in, dismiss memory, and in-progress panel).
  const [panelChoiceByScope, setPanelChoiceByScope] = useState<Record<string, MainDockInlinePanel | undefined>>({});
  const [dismissedIdsByScope, setDismissedIdsByScope] = useState<Record<string, string[]>>({});
  const [selectedCardIdByScope, setSelectedCardIdByScope] = useState<Record<string, string | null>>({});
  const [showAllByScope, setShowAllByScope] = useState<Record<string, boolean>>({});
  const [doneOpenByScope, setDoneOpenByScope] = useState<Record<string, boolean>>({});
  const [escalationReceiptsByScope, setEscalationReceiptsByScope] = useState<
    Record<string, EscalationResolvedReceipt[]>
  >({});
  const hasNewUndismissedApproval = useMemo(() => {
    if (approvalCards.length === 0) return false;
    const dismissed = new Set(dismissedIdsByScope[scopeKey] ?? []);
    // A gate already visible in the timeline should not also pop the dock open.
    // The full approval options remain accessible from the dock on demand.
    return approvalCards.some(card => {
      const gate = card.kind === 'thread_approval' ? 'approval:' + card.approvalId
        : card.kind === 'thread_input' ? 'input:' + card.inputId
        : card.kind === 'core_action_proposal' ? 'action:' + card.proposalId : null;
      return !dismissed.has(card.id) && !(gate && inlineGateIds?.includes(gate));
    });
  }, [approvalCards, dismissedIdsByScope, scopeKey, inlineGateIds]);

  const panelChoice = panelChoiceByScope[scopeKey];
  const activeSupPanel: MainDockInlinePanel = useMemo(() => {
    if (openTab === 'done') return 'done';
    if (openTab === 'approvals' && approvalCards.length > 0) return 'approvals';
    if (panelChoice === 'dispatched' && showDispatched) return 'dispatched';
    if (panelChoice === 'in_progress') return 'in_progress';
    if (panelChoice === 'unseen_done') return unseenDoneTasks.length > 0 ? 'unseen_done' : null;
    if (panelChoice === 'done') return doneTasks.length > 0 ? 'done' : null;
    if (panelChoice === 'approvals') return approvalCards.length > 0 ? 'approvals' : null;
    if (hasNewUndismissedApproval) return 'approvals';
    return null;
  }, [openTab, approvalCards.length, unseenDoneTasks.length, doneTasks.length, panelChoice, hasNewUndismissedApproval, showDispatched]);

  useEffect(() => {
    onActivePanelChange?.(activeSupPanel);
  }, [activeSupPanel, onActivePanelChange]);

  const rawSelectedCardId = selectedCardIdByScope[scopeKey] ?? null;
  const activeDecisionCard = useMemo(
    () => (rawSelectedCardId ? approvalCards.find((c) => c.id === rawSelectedCardId) ?? null : null),
    [rawSelectedCardId, approvalCards],
  );

  const closeSupPanel = useCallback(() => {
    setDismissedIdsByScope((prev) => ({
      ...prev,
      [scopeKey]: approvalCards.map((c) => c.id),
    }));
    setPanelChoiceByScope((prev) => ({ ...prev, [scopeKey]: null }));
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
    if (openTab) setOpenTab?.(null);
  }, [scopeKey, approvalCards, openTab, setOpenTab]);

  const handleOpenCardThread = useCallback(
    (targetThreadId: string, turnId?: string | null, taskRef?: { taskId?: string | null; settledAt?: string | null }) => {
      if (targetThreadId !== thread.id) {
        const matched = taskRef?.taskId
          ? null
          : classifiedTasks.find((item) => item.task.threadId === targetThreadId)?.task ?? null;
        const ref = {
          taskId: taskRef?.taskId ?? matched?.id ?? null,
          threadId: targetThreadId,
          settledAt: taskRef?.settledAt ?? matched?.settledAt ?? matched?.updatedAt ?? null,
        };
        if (state.markTaskSeen) state.markTaskSeen(ref);
        else recordLoopTaskSeen(ref);
      }
      closeSupPanel();
      if (targetThreadId === thread.id) {
        if (onFocusCurrentThread) {
          onFocusCurrentThread(turnId);
        } else if (typeof document !== 'undefined') {
          const input = document.querySelector<HTMLTextAreaElement>('.composer-slot .composer textarea');
          input?.focus();
        }
        return;
      }
      onOpenThread(targetThreadId);
    },
    [closeSupPanel, thread.id, onFocusCurrentThread, onOpenThread, classifiedTasks, state],
  );

  const selectSupPanel = useCallback((next: NonNullable<MainDockInlinePanel>) => {
    if (activeSupPanel === next) {
      closeSupPanel();
      return;
    }
    if (next !== 'approvals' && approvalCards.length > 0) {
      setDismissedIdsByScope((prev) => ({
        ...prev,
        [scopeKey]: approvalCards.map((c) => c.id),
      }));
    }
    setPanelChoiceByScope((prev) => ({ ...prev, [scopeKey]: next }));
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
    if (openTab) setOpenTab?.(null);
  }, [activeSupPanel, closeSupPanel, approvalCards, scopeKey, setOpenTab]);

  const clearSelectedCard = useCallback(() => {
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
  }, [scopeKey]);

  const runDetailApprovalAction = useCallback(
    async (busyKey: string, action: () => Promise<unknown>) => {
      const originScope = scopeKey;
      await runScopedApprovalAction(busyKey, action);
      setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
    },
    [scopeKey],
  );

  interface InlineDecisionOption {
    keyNum: number;
    label: string;
    primary?: boolean;
    isEsc?: boolean;
    disabled?: boolean;
    onSelect: () => void;
  }

  interface ApprovalRowMeta {
    id: string;
    kind: StewardInlineCard['kind'];
    title: string;
    subtitle: string;
    badgeKind: 'check' | 'shield' | 'question';
    statusTag: string;
  }

  const buildApprovalRowMeta = useCallback((card: LoopMatterState['approvalCards'][number]): ApprovalRowMeta => {
    if (card.kind === 'escalation_approval') {
      const targetShort = formatScopeFolderTail(card.requestedCwd) || card.requestedCwd;
      const permLabel = formatEscalationPermissionMode(card.requestedPermissionMode);
      const subtitle =
        card.reason === 'permission_escalation' && permLabel
          ? t('loopx.stewardCard.escalation.subPermission', permLabel)
          : t('loopx.stewardCard.escalation.subCrossDir', targetShort);
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle,
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'review_escalated') {
      const cleaned = cleanReadableSummary(card.summary);
      const sub = cleaned && cleaned.length <= 42
        ? t('mainConv.sup.doneVerifyWith', cleaned)
        : t('mainConv.sup.doneVerify');
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title),
        subtitle: sub,
        badgeKind: 'check',
        statusTag: t('mainConv.sup.tagReview'),
      };
    }
    if (card.kind === 'thread_approval') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle: t('mainConv.sup.needApprove', source),
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'plan_approval') {
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle: t('mainConv.sup.needApprove', card.ownerSteps[0] ?? t('mainConv.dock.status.waiting')),
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'free_text_question') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.question),
        subtitle: t('mainConv.sup.needAnswer', source),
        badgeKind: 'question',
        statusTag: t('mainConv.sup.tagAnswer'),
      };
    }
    if (card.kind === 'thread_input') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title),
        subtitle: t('mainConv.sup.needAnswer', source),
        badgeKind: 'question',
        statusTag: t('mainConv.sup.tagAnswer'),
      };
    }
    return {
      id: card.id,
      kind: card.kind,
      title: cleanCardDisplayText(
        card.kind === 'core_action_proposal'
          ? card.summary
          : card.kind === 'followup_due'
            ? card.prompt
            : card.title,
      ),
      subtitle: t('mainConv.sup.proposalSub'),
      badgeKind: 'shield',
      statusTag: t('mainConv.sup.tagApprove'),
    };
  }, [thread.id]);

  const inlineDecisionMeta = useMemo(() => {
    if (!activeDecisionCard) return null;
    const card = activeDecisionCard;
    if (card.kind === 'thread_approval') {
      const isSelfThread = card.threadId === thread.id;
      const busy = approvalBusySet.has(card.approvalId);
      const allowOnce = card.options.find((o) => o.kind === 'allow_once') ?? card.options.find((o) => o.kind.startsWith('allow'));
      const allowAlways = card.options.find((o) => o.kind === 'allow_always');
      const rejectOpt = card.options.find((o) => o.kind.startsWith('reject')) ?? card.options.find((o) => !o.kind.startsWith('allow'));
      const opts: InlineDecisionOption[] = [];
      if (allowOnce) {
        opts.push({
          keyNum: 1,
          label: allowOnce.name,
          primary: true,
          disabled: busy,
          onSelect: () => {
            void runDetailApprovalAction(card.approvalId, () =>
              api.decide(card.approvalId, { optionId: allowOnce.optionId }),
            );
          },
        });
      }
      if (allowAlways && allowAlways.optionId !== allowOnce?.optionId) {
        opts.push({
          keyNum: opts.length + 1,
          label: allowAlways.name,
          disabled: busy,
          onSelect: () => {
            void runDetailApprovalAction(card.approvalId, () =>
              api.decide(card.approvalId, { optionId: allowAlways.optionId }),
            );
          },
        });
      }
      if (rejectOpt) {
        opts.push({
          keyNum: opts.length + 1,
          label: t('mainConv.decision.rejectEsc', rejectOpt.name),
          isEsc: true,
          disabled: busy,
          onSelect: () => {
            void runDetailApprovalAction(card.approvalId, () =>
              api.decide(card.approvalId, { optionId: rejectOpt.optionId }),
            );
          },
        });
      }
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null as string | null,
        options: opts,
        coreProposal: null as Extract<StewardInlineCard, { kind: 'core_action_proposal' }> | null,
        escalationCard: null as EscalationApprovalCardData | null,
      };
    }
    if (card.kind === 'escalation_approval') {
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: t('mainConv.dock.approvals'),
        sourceThreadId: null,
        preview: null,
        options: [],
        coreProposal: null,
        escalationCard: card,
      };
    }
    if (card.kind === 'plan_approval') {
      const busyKey = `plan:${card.planId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: card.ownerSteps.join(' · ') || t('mainConv.dock.status.waiting'),
        sourceThreadId: null as string | null,
        preview: card.tasks.map(planTaskSummary).join('\n\n'),
        options: [
          {
            keyNum: 1,
            label: t('mainConv.dock.approve'),
            primary: true,
            disabled: busy,
            onSelect: () => void runDetailApprovalAction(busyKey, () => api.stewardApprovePlan(card.planId)),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('common.cancel')),
            isEsc: true,
            disabled: busy,
            onSelect: () => void runDetailApprovalAction(busyKey, () => api.stewardRejectPlan(card.planId)),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'review_escalated') {
      const isSelfThread = Boolean(card.threadId && card.threadId === thread.id);
      const busyKey = `review:${card.taskId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.title),
        sourceLabel: t('mainConv.dock.status.reviewing'),
        sourceThreadId: isSelfThread ? null : (card.threadId ?? null),
        preview: cleanReadableSummary(card.summary),
        options: [
          {
            keyNum: 1,
            label: t('mainConv.dock.acceptReview'),
            primary: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardReviewTask(card.taskId, { expectedLastTurnId: card.turnId, action: 'accept' }),
              ),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('mainConv.dock.reworkReview')),
            isEsc: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardReviewTask(card.taskId, { expectedLastTurnId: card.turnId, action: 'rework' }),
              ),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'thread_input') {
      const isSelfThread = card.threadId === thread.id;
      return {
        title: cleanCardDisplayText(card.title),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null,
        options: [
          {
            keyNum: 1,
            label: isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`,
            primary: true,
            onSelect: () => handleOpenCardThread(card.threadId),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'free_text_question') {
      const isSelfThread = card.threadId === thread.id;
      const busyKey = `question:${card.threadId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.question),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null,
        options: [
          {
            keyNum: 1,
            label: isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`,
            primary: true,
            onSelect: () => handleOpenCardThread(card.threadId, card.turnId),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('app.dismiss')),
            isEsc: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardDismissFreeTextQuestion(card.threadId),
              ),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'core_action_proposal') {
      return {
        title: cleanCardDisplayText(card.summary),
        sourceLabel: t('mainConv.dock.approvals'),
        sourceThreadId: null,
        preview: null,
        options: [],
        coreProposal: card,
        escalationCard: null,
      };
    }
    return null;
  }, [activeDecisionCard, approvalBusySet, api, thread.id, handleOpenCardThread, runDetailApprovalAction]);

  const showDetailCard = Boolean(activeSupPanel === 'approvals' && inlineDecisionMeta);
  const decisionOptsRef = useRef<InlineDecisionOption[]>([]);
  decisionOptsRef.current = showDetailCard && inlineDecisionMeta ? inlineDecisionMeta.options : [];

  // Keyboard shortcuts 1 / 2 / 3 and Esc when inspecting a pending item in detail view (safe outside inputs/modals/popovers).
  useEffect(() => {
    if (!showDetailCard || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
      const active = document.activeElement as HTMLElement | null;
      if (active && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT' || active.tagName === 'SELECT' || active.isContentEditable)) {
        return;
      }
      if (
        document.querySelector(
          '[role="dialog"], .menu-float, .pop-panel, .dock-panel, .files-panel, .terminal-panel, .git-panel, .trace-panel, .trace-side',
        )
      ) {
        return;
      }
      const opts = decisionOptsRef.current;
      if (e.key === 'Escape') {
        const escOpt = opts.find((o) => o.isEsc && !o.disabled);
        if (escOpt) {
          e.preventDefault();
          e.stopPropagation();
          escOpt.onSelect();
        } else {
          e.preventDefault();
          e.stopPropagation();
          clearSelectedCard();
        }
        return;
      }
      if (e.key === '1' || e.key === '2' || e.key === '3') {
        const match = opts.find((o) => String(o.keyNum) === e.key && !o.disabled);
        if (match) {
          e.preventDefault();
          e.stopPropagation();
          match.onSelect();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showDetailCard, clearSelectedCard]);

  const activeScopeEscalationIds = new Set(
    approvalCards
      .filter((c): c is EscalationApprovalCardData => c.kind === 'escalation_approval')
      .map((c) => c.proposalId),
  );
  const retainedEscalationReceipts = (escalationReceiptsByScope[scopeKey] ?? []).filter(
    (r) => r.decision === 'approve' && !activeScopeEscalationIds.has(r.proposalId),
  );
  const recordEscalationReceipt = useCallback(
    (receipt: EscalationResolvedReceipt) => {
      if (receipt.decision !== 'approve') return;
      const originScope = scopeKey;
      setEscalationReceiptsByScope((prev) => ({
        ...prev,
        [originScope]: [
          receipt,
          ...(prev[originScope] ?? []).filter((item) => item.proposalId !== receipt.proposalId),
        ],
      }));
      setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
    },
    [scopeKey],
  );
  const dismissEscalationReceipt = useCallback(
    (proposalId: string) => {
      const originScope = scopeKey;
      setEscalationReceiptsByScope((prev) => ({
        ...prev,
        [originScope]: (prev[originScope] ?? []).filter((item) => item.proposalId !== proposalId),
      }));
    },
    [scopeKey],
  );

  // An older installation may have granted recovery for future host work.
  // Keep a way to withdraw consent, even when the scope has no running tasks.
  const canRevoke = Boolean(state.surface?.loopStandingSupervision);
  const showProgress = inProgressTasks.length > 0 || canRevoke;
  const hasTaskPanel = approvalCards.length > 0 || retainedEscalationReceipts.length > 0 ||
    classifiedTasks.length > 0 || showProgress || showDispatched || openTab === 'approvals';

  const showAllApprovals = Boolean(showAllByScope[scopeKey]);
  const doneExpanded = Boolean(doneOpenByScope[scopeKey]);
  const visibleApprovalCards = showAllApprovals || approvalCards.length <= 4 ? approvalCards : approvalCards.slice(0, 4);

  if (!hasTaskPanel) {
    return null;
  }

  return (
    <section
      className="main-dock is-inline"
      data-goal-id={goalId}
      data-thread-id={thread.id}
      aria-label={t('mainConv.dock.label')}
    >
      {retainedEscalationReceipts.length > 0 && (
        <div className="steward-chat-retained-receipts">
          {retainedEscalationReceipts.map((receipt) => (
            <EscalationReceiptBar
              key={receipt.proposalId}
              receipt={receipt}
              onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
              onDismiss={dismissEscalationReceipt}
            />
          ))}
        </div>
      )}
      {activeSupPanel === 'approvals' && approvalCards.length > 0 && (
        <article
          className="wb-sup-card"
          data-testid={showDetailCard ? 'wb-inline-decision-card' : 'wb-sup-approvals-card'}
          aria-label={t('mainConv.dock.approvals')}
        >
          {currentApproval.notice && (
            <p className="main-dock-note" role="status">{currentApproval.notice}</p>
          )}
          {currentApproval.error && (
            <p className="main-dock-error" role="alert">{currentApproval.error}</p>
          )}

          {showDetailCard && inlineDecisionMeta ? (
            <>
              <div className="wb-sup-head">
                <button
                  type="button"
                  className="wb-sup-back"
                  data-testid="wb-sup-back"
                  onClick={clearSelectedCard}
                >
                  <span aria-hidden="true">‹</span>
                  <span>{t('mainConv.sup.backCount', approvalCards.length)}</span>
                </button>
                <div className="wb-sup-head-actions">
                  {inlineDecisionMeta.sourceThreadId && inlineDecisionMeta.sourceThreadId !== thread.id && (
                    <button
                      type="button"
                      className="wb-sup-pill-btn"
                      data-testid="wb-decision-open-source"
                      onClick={() => handleOpenCardThread(inlineDecisionMeta.sourceThreadId!)}
                    >
                      {t('mainConv.dock.openChild')} ↗
                    </button>
                  )}
                  <button
                    type="button"
                    className="wb-sup-pill-btn"
                    data-testid="wb-sup-all-btn"
                    onClick={clearSelectedCard}
                  >
                    {t('mainConv.sup.all')}
                  </button>
                  <button
                    type="button"
                    className="wb-sup-close"
                    data-testid="wb-sup-close"
                    aria-label={t('mainConv.dock.close')}
                    onClick={closeSupPanel}
                  >
                    <IconClose size={14} />
                  </button>
                </div>
              </div>


              {inlineDecisionMeta.coreProposal ? (
                <div className="wb-sup-detail-body">
                  <CoreActionProposalCard
                    proposal={toCoreActionProposal(inlineDecisionMeta.coreProposal)}
                    token={token}
                    onChanged={reloadNow}
                    onOpenGoal={onOpenGoal}
                    onDismiss={(proposalId) =>
                      runDetailApprovalAction(`proposal:${proposalId}`, () =>
                        api.stewardDismissCoreAction(proposalId),
                      )
                    }
                  />
                </div>
              ) : inlineDecisionMeta.escalationCard ? (
                <div className="wb-sup-detail-body">
                  <EscalationApprovalCard
                    card={inlineDecisionMeta.escalationCard}
                    api={api}
                    onChanged={reloadNow}
                    onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
                    onResolved={recordEscalationReceipt}
                  />
                </div>
              ) : (
                <div className="wb-sup-detail-body">
                  <div className="wb-decision-title">{inlineDecisionMeta.title}</div>
                  {inlineDecisionMeta.preview && (
                    <div className="wb-decision-preview">{inlineDecisionMeta.preview}</div>
                  )}
                  <div className="wb-decision-options">
                    {inlineDecisionMeta.options.map((opt) => (
                      <button
                        key={opt.keyNum}
                        type="button"
                        className={`wb-decision-opt${opt.primary ? ' is-primary' : ''}`}
                        data-testid={`wb-decision-opt-${opt.keyNum}`}
                        disabled={opt.disabled}
                        onClick={opt.onSelect}
                      >
                        <span className="wb-decision-num" aria-hidden="true">{opt.keyNum}</span>
                        <span>{opt.label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : approvalCards.length > 0 ? (
            <>
              <div className="wb-sup-head">
                <span className="wb-sup-head-title">{t('mainConv.dock.approvals')}</span>
                <div className="wb-sup-head-actions">
                  <button
                    type="button"
                    className="wb-sup-pill-btn"
                    data-testid="wb-sup-all-btn"
                    onClick={() => {
                      if (approvalCards.length > 4 && !showAllApprovals) {
                        setShowAllByScope((prev) => ({ ...prev, [scopeKey]: true }));
                      } else if (onOpenOverview) {
                        onOpenOverview();
                      } else {
                        setShowAllByScope((prev) => ({ ...prev, [scopeKey]: !prev[scopeKey] }));
                      }
                    }}
                  >
                    {t('mainConv.sup.all')}
                  </button>
                  <button
                    type="button"
                    className="wb-sup-close"
                    data-testid="wb-sup-close"
                    aria-label={t('mainConv.dock.close')}
                    onClick={closeSupPanel}
                  >
                    <IconClose size={14} />
                  </button>
                </div>
              </div>
              {approvalCards.length === 1 && approvalCards[0]!.kind === 'escalation_approval' ? (
                <div className="wb-sup-detail-body">
                  <EscalationApprovalCard
                    card={approvalCards[0]!}
                    api={api}
                    onChanged={reloadNow}
                    onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
                    onResolved={recordEscalationReceipt}
                  />
                </div>
              ) : (
                <div className="wb-sup-list" role="list">
                  {visibleApprovalCards.map((card) => {
                    const row = buildApprovalRowMeta(card);
                    return (
                      <button
                        key={card.id}
                        type="button"
                        role="listitem"
                        className="wb-sup-row"
                        data-testid="wb-sup-row"
                        data-card-id={card.id}
                        data-card-kind={card.kind}
                        onClick={() => setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: card.id }))}
                      >
                        <span className={`wb-sup-dot is-${row.badgeKind}`} aria-hidden="true" />
                        <span className="wb-sup-row-main">
                          <span className="wb-sup-row-title">{row.title}</span>
                          <span className="wb-sup-row-sub">
                            <span className={`wb-sup-sub-badge is-${row.badgeKind}`} aria-hidden="true">
                              {row.badgeKind === 'check' ? '✓' : row.badgeKind === 'question' ? '?' : '!'}
                            </span>
                            <span className="wb-sup-row-sub-text">{row.subtitle}</span>
                          </span>
                        </span>
                        <span className="wb-sup-row-right">
                          <span className="wb-sup-row-status">{row.statusTag}</span>
                          <span className="wb-sup-row-chev" aria-hidden="true">›</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </>
          ) : null}
        </article>
      )}

      {activeSupPanel === 'dispatched' && (
        <article className="wb-sup-card" data-testid="wb-sup-dispatched-card" aria-label={dispatchTitle}>
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{dispatchTitle}</span>
            <div className="wb-sup-head-actions">
              {onOpenOverview && <button type="button" className="wb-sup-pill-btn" onClick={onOpenOverview}>{t('loopx.tabOverview')}</button>}
              <button type="button" className="wb-sup-close" data-testid="wb-sup-close" aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}><IconClose size={14} /></button>
            </div>
          </div>
          <DispatchedAgentList dock summary={dockDispatched} agents={agents} coreFailure={coreFailure}
            onOpenThread={onOpenThread} onOpenSteward={openSteward && (() => openSteward(goalId))}
            onOpenConversation={onOpenOverview ?? (onOpenGoal && (() => onOpenGoal(goalId)))} />
        </article>
      )}
      {activeSupPanel === 'in_progress' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-progress-card"
          aria-label={t('mainConv.dock.inProgress')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.inProgress')}</span>
            <div className="wb-sup-head-actions">
              {canRevoke && (
                <button type="button" className="wb-sup-pill-btn" data-testid="wb-revoke-legacy-recovery"
                  disabled={approvalBusySet.has('recovery')}
                  onClick={() => void runScopedApprovalAction('recovery', () => api.revokeLoopRecovery(goalId, thread.id))}>
                  {t('mainConv.recovery.revoke')}
                </button>
              )}
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>

          {currentApproval.error && <p className="main-dock-error" role="alert">{currentApproval.error}</p>}
          <div className="wb-sup-list" role="list">
            {inProgressTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noInProgress')}</p>
            ) : (
              inProgressTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                const permLbl = taskPermissionLabel(item.task);
                const wsLbl = taskWorkspaceName(item.task);
                return (
                  <button
                    key={item.task.id}
                    type="button"
                    role="listitem"
                    className="wb-sup-row is-task"
                    data-testid="wb-sup-task-row"
                    data-task-id={item.task.id}
                    disabled={!item.task.threadId}
                    onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                  >
                    <span className="wb-sup-task-dot" aria-hidden="true" />
                    <span className="wb-sup-row-main">
                      <span className="wb-sup-row-title">{item.task.title}</span>
                      <span className="wb-sup-row-sub">
                        <span className="wb-sup-row-agent">
                          {agentInfo?.icon && (
                            <span className="wb-sup-row-agent-icon" aria-hidden="true">
                              <AgentMark path={agentInfo.icon} size={12} />
                            </span>
                          )}
                          <span>{agentLbl}</span>
                        </span>
                        {permLbl && (
                          <>
                            <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                            <span className="wb-sup-row-perm">{permLbl}</span>
                          </>
                        )}
                        {wsLbl && (
                          <>
                            <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                            <span className="wb-sup-row-sub-text">{wsLbl}</span>
                          </>
                        )}
                      </span>
                    </span>
                    <span className="wb-sup-row-right">
                      <span className="wb-sup-row-status is-muted">{taskStatusLabel(item)}</span>
                      {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                    </span>
                  </button>
                );
              })
            )}
          </div>

          {doneTasks.length > 0 && (
            <div className="wb-sup-done-section">
              <button
                type="button"
                className="wb-sup-done-toggle"
                data-testid="wb-sup-done-toggle"
                aria-expanded={doneExpanded}
                onClick={() => setDoneOpenByScope((prev) => ({ ...prev, [scopeKey]: !prev[scopeKey] }))}
              >
                <span>{t('mainConv.sup.pillDone', doneTasks.length)}</span>
                <span aria-hidden="true">{doneExpanded ? '⌄' : '›'}</span>
              </button>
              {doneExpanded && (
                <div className="wb-sup-done-list">
                  {doneTasks.map((item) => {
                    const agentInfo = agents.find((a) => a.id === item.task.agent);
                    const agentLbl = agentInfo?.label ?? item.task.agent;
                    return (
                      <button
                        key={item.task.id}
                        type="button"
                        className="wb-sup-done-row"
                        disabled={!item.task.threadId}
                        onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                      >
                        <span className="wb-sup-done-dot" aria-hidden="true" />
                        <span className="wb-sup-done-title">{item.task.title}</span>
                        <span className="wb-sup-done-agent">
                          {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={11} />}
                          <span>{agentLbl}</span>
                        </span>
                        {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </article>
      )}

      {activeSupPanel === 'unseen_done' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-unseen-done-card"
          aria-label={t('mainConv.dock.unseenDone')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.unseenDone')}</span>
            <div className="wb-sup-head-actions">
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>
          <div className="wb-sup-list" role="list">
            {unseenDoneTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noUnseenDone')}</p>
            ) : (
              unseenDoneTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                const summary = cleanReadableSummary(item.task.resultSummary);
                return (
                  <div
                    key={item.task.id}
                    role="listitem"
                    className="wb-sup-row is-task is-unseen-done"
                    data-testid="wb-sup-unseen-row"
                    data-task-id={item.task.id}
                  >
                    <button
                      type="button"
                      className="wb-sup-unseen-hit"
                      disabled={!item.task.threadId}
                      onClick={() =>
                        item.task.threadId &&
                        handleOpenCardThread(item.task.threadId, null, {
                          taskId: item.task.id,
                          settledAt: item.task.settledAt || item.task.updatedAt,
                        })
                      }
                    >
                      <span className={`loop-inline-dot is-${item.tone}`} aria-hidden="true" />
                      <span className="wb-sup-row-main">
                        <span className="wb-sup-row-title">{item.task.title}</span>
                        <span className="wb-sup-row-sub">
                          <span className="wb-sup-row-agent">
                            {agentInfo?.icon && (
                              <span className="wb-sup-row-agent-icon" aria-hidden="true">
                                <AgentMark path={agentInfo.icon} size={12} />
                              </span>
                            )}
                            <span>{agentLbl}</span>
                          </span>
                          {summary && (
                            <>
                              <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                              <span className="wb-sup-row-sub-text">{summary}</span>
                            </>
                          )}
                        </span>
                      </span>
                      <span className="wb-sup-row-right">
                        <span className="wb-sup-row-status is-unseen">{taskStatusLabel(item)}</span>
                        {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                      </span>
                    </button>
                    {item.isReviewing && (
                      <button
                        type="button"
                        className="wb-sup-pill-btn is-supervising wb-sup-unseen-accept"
                        data-testid="wb-sup-unseen-accept"
                        disabled={approvalBusySet.has(`accept:${item.task.id}`)}
                        onClick={() =>
                          void runScopedApprovalAction(`accept:${item.task.id}`, () =>
                            api.stewardReviewTask(item.task.id, { expectedLastTurnId: item.task.lastTurnId, verdict: 'accepted' }),
                          )
                        }
                      >
                        {t('mainConv.dock.acceptReview')}
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </article>
      )}

      {activeSupPanel === 'done' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-done-card"
          aria-label={t('mainConv.dock.done')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.done')}</span>
            <div className="wb-sup-head-actions">
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>
          <div className="wb-sup-list" role="list">
            {doneTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noDone')}</p>
            ) : (
              doneTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                return (
                  <button
                    key={item.task.id}
                    type="button"
                    role="listitem"
                    className="wb-sup-row is-task"
                    data-testid="wb-sup-done-row"
                    data-task-id={item.task.id}
                    disabled={!item.task.threadId}
                    onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                  >
                    <span className={`loop-inline-dot is-${item.tone}`} aria-hidden="true" />
                    <span className="wb-sup-row-main">
                      <span className="wb-sup-row-title">{item.task.title}</span>
                      <span className="wb-sup-row-sub">
                        <span className="wb-sup-row-agent">
                          {agentInfo?.icon && (
                            <span className="wb-sup-row-agent-icon" aria-hidden="true">
                              <AgentMark path={agentInfo.icon} size={12} />
                            </span>
                          )}
                          <span>{agentLbl}</span>
                        </span>
                      </span>
                    </span>
                    <span className="wb-sup-row-right">
                      <span className={`wb-sup-row-status${item.tone === 'error' ? ' is-error' : ' is-muted'}`}>
                        {taskStatusLabel(item)}
                      </span>
                      {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </article>
      )}

      <div className="wb-sup-pills" data-testid="wb-sup-pills" role="tablist" aria-label={t('mainConv.dock.label')}>
        {approvalCards.length > 0 && (
          <button
            type="button"
            role="tab"
            aria-selected={activeSupPanel === 'approvals'}
            className={`wb-sup-pill is-needs${activeSupPanel === 'approvals' ? ' is-active' : ''}`}
            data-testid="wb-pill-approvals"
            onClick={() => selectSupPanel('approvals')}
          >
            {t('mainConv.sup.pillNeeds', approvalCards.length)}
          </button>
        )}
        {showProgress && (
          <button
            type="button"
            role="tab"
            aria-selected={activeSupPanel === 'in_progress'}
            className={`wb-sup-pill is-progress${activeSupPanel === 'in_progress' ? ' is-active' : ''}`}
            data-testid="wb-pill-in-progress"
            onClick={() => selectSupPanel('in_progress')}
          >
            <span>
              {inProgressTasks.length > 0
                ? t('mainConv.sup.pillInProgress', inProgressTasks.length)
                : t('mainConv.recovery.legacy')}
            </span>
          </button>
        )}
        {showDispatched && (
          <button type="button" role="tab" aria-selected={activeSupPanel === 'dispatched'}
            className={`wb-sup-pill is-progress is-dispatched${activeSupPanel === 'dispatched' ? ' is-active' : ''}`}
            data-testid="wb-pill-dispatched" onClick={() => selectSupPanel('dispatched')}>
            {dockDispatched.liveCount > 0 && <span className="sidebar-ws-dot is-running" aria-hidden="true" />}
            <span>{dockDispatched.activeCount
              ? t('loopx.dispatch.active', dockDispatched.activeCount) + ' · ' + dockDispatched.activeEntries[0].displayName
              : t('loopx.dispatch.records', dockDispatched.entries.length)}</span>
          </button>
        )}
        {unseenDoneTasks.length > 0 && (
          <button
            type="button"
            role="tab"
            aria-selected={activeSupPanel === 'unseen_done'}
            className={`wb-sup-pill is-unseen${activeSupPanel === 'unseen_done' ? ' is-active' : ''}`}
            data-testid="wb-pill-unseen-done"
            onClick={() => selectSupPanel('unseen_done')}
          >
            <span className="wb-sup-unseen-dot" aria-hidden="true" />
            <span>{t('mainConv.sup.pillUnseenDone', unseenDoneTasks.length)}</span>
          </button>
        )}
        {doneTasks.length > 0 && (
          <button
            type="button"
            role="tab"
            aria-selected={activeSupPanel === 'done'}
            className={`wb-sup-pill is-done${activeSupPanel === 'done' ? ' is-active' : ''}`}
            data-testid="wb-pill-done"
            onClick={() => selectSupPanel('done')}
          >
            <span>{t('mainConv.sup.pillDone', doneTasks.length)}</span>
          </button>
        )}
      </div>
    </section>
  );
}
