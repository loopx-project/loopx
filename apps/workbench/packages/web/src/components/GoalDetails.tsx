import { Fragment, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { Thread } from '../api';
import { failureLabel, loopxFailureOf, type LoopxGoal } from '../loopx/status';
import { fetchGoalDetail, type LoopxGoalDetail } from '../loopx/goal-detail';
import { goalConversation, type GoalSection } from '../loopx/goal-navigation';
import { isPlaceholderGoalText } from '../loopx/goal-summary';
import { statusWord } from '../loopx/launch';
import { fetchManagedExecutors, hasRegisteredExternalThreads, probeOriginalConversations, type OriginalConversationsProbe } from '../loopx/original-conversations';
import { formatDateTime, t } from '../i18n';
import { GoalTasks } from './GoalTasks';
import { GoalControllerProfile } from './GoalControllerProfile';
import { OriginalConversations } from './OriginalConversations';
import { GoalFiles } from './GoalFiles';
import { GoalAcceptance } from './GoalAcceptance';
import { GoalResearch } from './GoalResearch';
import { GoalReports } from './GoalReports';
import { GoalEvidenceCard } from './GoalEvidenceCard';
import { GoalStartupEvidenceSlot } from './GoalOverviewStartup';
import { GoalGovernance } from './GoalGovernance';
import { Popover } from './Popover';
import { IconCheck, IconChevron } from './icons';

type GoalDetailTabId = GoalSection | 'controller-profile';

/** High-frequency sections kept directly on the single-row reader navigation bar. */
const DIRECT_PRIMARY_TABS: readonly GoalDetailTabId[] = ['overview', 'tasks', 'files'];

/** Heavy readers mount only after their section is opened, and stop reading when it closes. */
function GoalDetailSection({ label, children, initiallyOpen = false, forceOpenSignal = 0 }: { label: string; children: ReactNode; initiallyOpen?: boolean; forceOpenSignal?: number }) {
  const [open, setOpen] = useState(initiallyOpen);
  useEffect(() => { if (initiallyOpen) setOpen(true); }, [initiallyOpen]);
  useEffect(() => { if (forceOpenSignal > 0) setOpen(true); }, [forceOpenSignal]);
  return <section className="goal-detail-section">
    <button type="button" className="goal-detail-toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
      <IconChevron size={12} open={open} /><span>{label}</span>
    </button>
    {open && <div className="goal-detail-body">{children}</div>}
  </section>;
}

/** The scoped overview is read only after its disclosure opens. */
function GoalOverviewRead({
  token,
  goalId,
  goal,
  compactOverview,
  onRefresh,
}: {
  token?: string;
  goalId: string;
  goal?: LoopxGoal;
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
  onRefresh?: () => void;
}) {
  const [read, setRead] = useState<{ detail: LoopxGoalDetail | null; error: string | null }>({ detail: null, error: null });
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setRead({ detail: null, error: null });
    void fetchGoalDetail(token, goalId, { signal: controller.signal }).then(
      detail => { if (active) setRead({ detail, error: null }); },
      cause => { if (active && !controller.signal.aborted) setRead({ detail: null, error: failureLabel(loopxFailureOf(cause)) }); },
    );
    return () => { active = false; controller.abort(); };
  }, [token, goalId, revision]);
  if (read.error) return <p className="goal-failure" role="alert">{read.error} <button type="button" className="ghost" onClick={() => { setRevision(value => value + 1); onRefresh?.(); }}>{t('common.retry')}</button></p>;
  if (!read.detail) return <p className="goal-empty" role="status">{t('common.loading')}</p>;
  const detail = read.detail;
  const observation = detail.hostTurns;
  const openTurns = observation?.threads.filter(row => row.state === 'turn_open').length ?? 0;
  const soonestMonitor = detail.monitors[0] ?? null;
  const nextWakeText = soonestMonitor?.nextDueAt
    ? (Date.parse(soonestMonitor.nextDueAt) <= Date.now()
        ? `${t('loopx.monitors.dueNow')} · ${formatDateTime(soonestMonitor.nextDueAt)}`
        : formatDateTime(soonestMonitor.nextDueAt))
    : t('loopx.monitors.unscheduled');
  const objective = goal?.objective && !isPlaceholderGoalText(goal.objective) ? goal.objective : null;
  const recommendation = detail.recommendedAction && !isPlaceholderGoalText(detail.recommendedAction) ? detail.recommendedAction : null;
  return <div className="goal-detail-overview">
    {!compactOverview?.hideStatus && <p>{statusWord(detail.status ?? goal?.status ?? 'unknown')}</p>}
    {!compactOverview?.hideObjective && objective && <p className="goal-detail-objective">{objective}</p>}
    {!compactOverview?.hideTodoProgress && <p>{t('loopx.overview.todoProgress', detail.userTodos.done + detail.agentTodos.done, detail.userTodos.total + detail.agentTodos.total)}</p>}
    {detail.monitors.length > 0 && (
      <p className="goal-detail-monitors">
        {t('loopx.monitors.summaryLine', detail.monitors.length, nextWakeText)}
        {soonestMonitor?.cadence ? ` · ${soonestMonitor.cadence}` : ''}
      </p>
    )}
    {detail.channel?.configured && detail.channel.targetRef && (
      <p className="goal-detail-monitors">
        {t('loopx.notify.group', detail.channel.targetRef)}
        {' · '}
        {detail.channel.enabled ? t('loopx.notify.bound') : t('loopx.notify.disabled')}
      </p>
    )}
    {observation ? <details className="goal-host-turns">
      <summary>{t('loopx.hostTurns.title')}
        {(observation.complete || openTurns > 0) && <> · {t('loopx.hostTurns.open', openTurns)}</>}
        {!observation.complete && <> · {t('loopx.hostTurns.partial')}</>}
      </summary>
      <p>{t('loopx.hostTurns.observed')} <time dateTime={observation.observedAt}>{formatDateTime(observation.observedAt)}</time></p>
      <ul>{observation.threads.map((row, index) => <li key={index}>
        {row.agent} · {row.host} · {t(`loopx.hostTurns.${row.state}`)}
        {row.lastEventAt && <> · {t('loopx.hostTurns.lastEvent')} <time dateTime={row.lastEventAt}>{formatDateTime(row.lastEventAt)}</time></>}
      </li>)}</ul>
    </details> : <p>{t('loopx.hostTurns.unavailable')}</p>}
    {recommendation && <p className="goal-detail-recommendation">{recommendation}</p>}
    <button type="button" className="ghost" onClick={() => { setRevision(value => value + 1); onRefresh?.(); }}>{t('loopx.goal.refresh')}</button>
  </div>;
}

/** Shared in-place Goal details; an unbound Core Goal is a read-only reader. */
export function GoalDetails({ token, goalId, machineAvailable = true, goal, threads, refreshKey = 0, onBrowseFiles, onOpenConversation, directReader, section = null, reportId = null, onSectionChange, onSelectReport, onChanged, compactOverview, loadingInventory = false }: {
  machineAvailable?: boolean;
  token?: string; goalId: string; goal?: LoopxGoal; threads: Thread[]; refreshKey?: number;
  onBrowseFiles: (threadId: string) => void; onOpenConversation?: () => void;
  directReader?: boolean;
  /** Allow scoped overview evidence while the hub is still resolving the Goal inventory. */
  loadingInventory?: boolean;
  /** The section a link named, open from the start. */
  section?: GoalSection | null;
  reportId?: string | null;
  /** Called when the direct reader changes to a hash-addressable GoalSection (user click or auto-focus). */
  onSectionChange?: (section: GoalSection) => void;
  onSelectReport?: (todoId: string | null) => void;
  onChanged?: () => void;
  /** Suppress overview lines already shown in a surrounding sidebar header/summary. */
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
}) {
  const bound = goalConversation(goalId, threads);
  const startupEvidence = useContext(GoalStartupEvidenceSlot);
  const boundRef = useRef(bound);
  boundRef.current = bound;
  const sectionRef = useRef(section);
  sectionRef.current = section;
  const reportIdRef = useRef(reportId);
  reportIdRef.current = reportId;
  const onSectionChangeRef = useRef(onSectionChange);
  onSectionChangeRef.current = onSectionChange;
  const [localRefresh, setLocalRefresh] = useState(0);
  const [probeRefresh, setProbeRefresh] = useState(0);
  const [selectedReportId, setSelectedReportId] = useState<string | null>(reportId ?? null);
  const [reportsFocused, setReportsFocused] = useState(section === 'reports' || Boolean(reportId));
  const [activeSection, setActiveSection] = useState<GoalDetailTabId>(reportId ? 'reports' : section ?? 'overview');
  const [conversationsMounted, setConversationsMounted] = useState(
    () => (reportId ? 'reports' : section ?? 'overview') === 'conversations',
  );
  const [externalRuns, setExternalRuns] = useState<{
    sessions: OriginalConversationsProbe;
    canLaunch: boolean;
  } | null>(null);
  const prepareExternalRuns = useRef<(() => Promise<void>) | null>(null);
  const [reportOpenNonce, setReportOpenNonce] = useState(0);
  const userSelectedRef = useRef(false);
  const autoFocusAllowedRef = useRef(true);
  const prevGoalIdRef = useRef(goalId);
  const prevReportIdRef = useRef(reportId);
  if (prevGoalIdRef.current !== goalId) {
    autoFocusAllowedRef.current = true;
  }

  useEffect(() => {
    const initialSection: GoalDetailTabId = reportId ? 'reports' : section ?? 'overview';
    const goalChanged = prevGoalIdRef.current !== goalId;
    const reportChanged = prevReportIdRef.current !== reportId;
    prevGoalIdRef.current = goalId;
    prevReportIdRef.current = reportId;
    userSelectedRef.current = false;
    if (goalChanged || reportChanged) {
      setSelectedReportId(reportId ?? null);
    }
    setActiveSection(initialSection);
    if (goalChanged) {
      setConversationsMounted(initialSection === 'conversations');
    } else if (initialSection === 'conversations') {
      setConversationsMounted(true);
    }
    if (section === 'reports' || reportId) setReportsFocused(true);
  }, [goalId, section, reportId]);

  const registeredAgentsKey = goal?.registeredAgents?.join('\0') ?? '';
  const goalStopped = goal?.activationState === 'stopped';
  useEffect(() => {
    setExternalRuns(null);
    // External runs already owns its directory when linked directly.
    if (!directReader || !registeredAgentsKey || sectionRef.current === 'conversations') return;
    const controller = new AbortController();
    const read = async () => {
      const sessions = await probeOriginalConversations(goalId, goal?.registeredAgents, token, controller.signal);
      if (controller.signal.aborted) return;
      // An empty directory is still actionable when Core can start a managed turn.
      let canLaunch = false;
      if (sessions === 'empty' && !goalStopped) {
        const executors = await fetchManagedExecutors(token, controller.signal).catch(() => []);
        if (controller.signal.aborted) return;
        canLaunch = executors.some(item => item.available);
      }
      setExternalRuns({ sessions, canLaunch });
      if (sessions === 'available' && autoFocusAllowedRef.current && !boundRef.current && !sectionRef.current && !reportIdRef.current && !userSelectedRef.current) {
        autoFocusAllowedRef.current = false;
        setConversationsMounted(true);
        setActiveSection('conversations');
        onSectionChangeRef.current?.('conversations');
      }
    };
    let pending: Promise<void> | undefined;
    const prepare = () => pending ??= read();
    prepareExternalRuns.current = prepare;
    // The explicit Overview cannot auto-focus External runs. Read its menu on demand.
    if (sectionRef.current !== 'overview') void prepare();
    return () => {
      controller.abort();
      prepareExternalRuns.current = null;
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [directReader, goalId, token, registeredAgentsKey, goalStopped, refreshKey, localRefresh, probeRefresh]);

  const handleMutated = () => {
    setLocalRefresh(v => v + 1);
    onChanged?.();
  };
  const selectDirectSection = (id: GoalDetailTabId) => {
    userSelectedRef.current = true;
    if (id === 'conversations') setConversationsMounted(true);
    setActiveSection(id);
    if (directReader && id !== 'controller-profile') {
      onSectionChangeRef.current?.(id);
    }
  };

  const evidenceRevision = refreshKey + localRefresh + probeRefresh;
  const startupEvidenceAttach = directReader && section === 'overview' && evidenceRevision === 0
    && startupEvidence?.goalId === goalId && startupEvidence.token === token
    ? startupEvidence.attach
    : undefined;
  const showControllerProfile = Boolean(bound?.loopx && (bound.agent === 'codex' || bound.loopx.goalAgentId === 'codex'));
  const sections: { id: GoalDetailTabId; label: string; open: boolean; body: ReactNode }[] = [
    { id: 'overview', label: t('loopx.tabOverview'), open: section === 'overview', body: (<>
      {startupEvidenceAttach ? <div ref={startupEvidenceAttach} />
        : <GoalEvidenceCard key={goalId} goalId={goalId} token={token} refreshKey={evidenceRevision} />}
      {loadingInventory ? <p role="status">{t('common.loading')}</p> : <GoalOverviewRead
        token={token}
        goalId={goalId}
        goal={goal}
        compactOverview={compactOverview}
        onRefresh={() => {
          autoFocusAllowedRef.current = false;
          setProbeRefresh(v => v + 1);
        }}
      />}
    </>) },
    ...(showControllerProfile && bound?.loopx ? [{
      id: 'controller-profile' as const,
      label: t('loopx.controller.profile.title'),
      open: false,
      body: <GoalControllerProfile key={bound.id} token={token} goalId={goalId} threadId={bound.id} writable={bound.loopx.permission === 'workspace_auto'} />,
    }] : []),
    { id: 'tasks', label: t('loopx.tabTasks'), open: section === 'tasks', body: (
      <GoalTasks token={token} goalId={goalId} refreshKey={refreshKey + localRefresh} readOnly={!bound} allowMonitorRunNow={Boolean(token) && goal?.activationState !== 'stopped'} onOpenReport={todoId => { setSelectedReportId(todoId); setReportsFocused(true); selectDirectSection('reports'); setReportOpenNonce(n => n + 1); onSelectReport?.(todoId); }} onChanged={handleMutated} />
    ) },
    { id: 'conversations', label: t('loopx.original.title'), open: section === 'conversations', body: (
      <OriginalConversations directReader={directReader} binding={bound?.loopx} key={goalId} token={token} goalId={goalId} agents={goal?.registeredAgents} hostTurns={goal?.hostTurns} />
    ) },
    { id: 'files', label: t('loopx.tabFiles'), open: section === 'files', body: (
      <GoalFiles token={token} goalId={goalId} threads={threads} onBrowse={onBrowseFiles} onOpenConversations={bound ? onOpenConversation : undefined} />
    ) },
    { id: 'acceptance', label: t('loopx.accept.title'), open: section === 'acceptance', body: (
      goal ? <GoalAcceptance token={token} goal={goal} readOnly={!bound} /> : <p className="goal-empty" role="status">{t('loopx.goal.stateUnavailable')}</p>
    ) },
    { id: 'research', label: t('loopx.tabResearch'), open: section === 'research', body: (
      <GoalResearch machineAvailable={machineAvailable} token={token} goalId={goalId} />
    ) },
    { id: 'reports', label: t('loopx.tabReports'), open: reportsFocused, body: (
      <GoalReports
        token={token}
        goalId={goalId}
        readOnly={!bound}
        availableAgents={goal?.registeredAgents ?? goal?.agents ?? []}
        initialReportId={selectedReportId}
        onSelectReport={todoId => {
          setSelectedReportId(todoId);
          onSelectReport?.(todoId);
        }}
        onChanged={handleMutated}
      />
    ) },
    { id: 'governance', label: t('loopx.tabGovernance'), open: section === 'governance', body: (
      <GoalGovernance token={token} goalId={goalId} readOnly={!bound} onChanged={handleMutated} />
    ) },
  ];

  const primarySections = DIRECT_PRIMARY_TABS
    .map(id => sections.find(item => item.id === id))
    .filter((item): item is (typeof sections)[number] => Boolean(item));
  // Observed external host threads are real read-only content, so they keep External runs reachable without Core sessions.
  const showConversationsInMenu =
    externalRuns?.sessions === 'available'
    || externalRuns?.sessions === 'error'
    || hasRegisteredExternalThreads(goal?.registeredAgents, goal?.hostTurns)
    || externalRuns?.canLaunch
    || section === 'conversations'
    || activeSection === 'conversations'
    || conversationsMounted;
  const overflowSections = sections.filter(item =>
    !DIRECT_PRIMARY_TABS.includes(item.id)
    && (item.id !== 'conversations' || showConversationsInMenu),
  );
  // Keep External runs at the tail of the More menu behind a subtle separator.
  const orderedOverflow = [
    ...overflowSections.filter(item => item.id !== 'conversations'),
    ...overflowSections.filter(item => item.id === 'conversations'),
  ];
  const activePanel = sections.find(item => item.id === activeSection) ?? sections[0];
  const activeOverflow = orderedOverflow.find(item => item.id === activePanel?.id) ?? null;
  const conversationsActive = activePanel?.id === 'conversations';

  return <div className="goal-details" data-goal-detail={goalId}>
    {directReader ? <>
      <nav className="managed-goal-sections" aria-label={t('loopx.tabs')}>
        {primarySections.map(item => <button type="button" key={item.id}
          data-testid={`managed-goal-tab-${item.id}`}
          aria-current={activePanel?.id === item.id ? 'page' : undefined}
          disabled={loadingInventory && item.id !== 'overview'}
          onClick={() => selectDirectSection(item.id)}>{item.label}</button>)}
        {orderedOverflow.length > 0 && (
          <Popover
            key={goalId}
            label={t('loopx.goal.moreSections')}
            disabled={loadingInventory}
            triggerClassName={`managed-goal-more-btn${activeOverflow ? ' is-active' : ''}`}
            triggerTestId="managed-goal-more"
            align="end"
            placement="below"
            panelClassName="managed-goal-more-menu"
            prepare={registeredAgentsKey && !externalRuns && !showConversationsInMenu
              ? () => prepareExternalRuns.current?.() ?? Promise.resolve()
              : undefined}
            trigger={
              <>
                <span className="managed-goal-more-label">
                  {activeOverflow ? activeOverflow.label : t('loopx.goal.moreSections')}
                </span>
                <IconChevron size={12} open />
              </>
            }
          >
            {(close) => orderedOverflow.map((item, idx) => {
              const selected = activePanel?.id === item.id;
              return (
                <Fragment key={item.id}>
                  {item.id === 'conversations' && idx > 0 && (
                    <div className="managed-goal-more-sep" role="separator" />
                  )}
                  <button
                    type="button"
                    role="menuitemradio"
                    aria-checked={selected}
                    data-testid={`managed-goal-more-${item.id}`}
                    data-probe-status={item.id === 'conversations' ? (externalRuns?.sessions ?? 'idle') : undefined}
                    className={`managed-goal-more-item${selected ? ' is-selected' : ''}`}
                    onClick={() => {
                      selectDirectSection(item.id);
                      close();
                    }}
                  >
                    <span>{item.label}</span>
                    {selected && <IconCheck size={13} />}
                  </button>
                </Fragment>
              );
            })}
          </Popover>
        )}
      </nav>
      {(conversationsMounted || conversationsActive) && (
        <div hidden={!conversationsActive}>
          <OriginalConversations
            directReader={directReader}
            active={conversationsActive}
            binding={bound?.loopx}
            key={goalId}
            token={token}
            goalId={goalId}
            agents={goal?.registeredAgents}
            hostTurns={goal?.hostTurns}
          />
        </div>
      )}
      {!conversationsActive && activePanel?.body}
    </> : sections.map(item => <GoalDetailSection key={item.id} label={item.label} initiallyOpen={item.open}
      forceOpenSignal={item.id === 'reports' ? reportOpenNonce : 0}>{item.body}</GoalDetailSection>)}
  </div>;
}
