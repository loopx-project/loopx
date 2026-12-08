import { useEffect, useState, type ReactNode } from 'react';
import type { Thread } from '../api';
import { failureLabel, loopxFailureOf, type LoopxGoal } from '../loopx/status';
import { fetchGoalDetail, peekGoalDetail, type LoopxGoalDetail } from '../loopx/goal-detail';
import { goalConversation, type GoalSection } from '../loopx/goal-navigation';
import { statusWord } from '../loopx/launch';
import { formatDateTime, t } from '../i18n';
import { GoalTasks } from './GoalTasks';
import { GoalControllerProfile } from './GoalControllerProfile';
import { OriginalConversations } from './OriginalConversations';
import { GoalFiles } from './GoalFiles';
import { GoalAcceptance } from './GoalAcceptance';
import { GoalResearch } from './GoalResearch';
import { GoalReports } from './GoalReports';
import { GoalGovernance } from './GoalGovernance';
import { IconChevron } from './icons';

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
}: {
  token?: string;
  goalId: string;
  goal?: LoopxGoal;
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
}) {
  const [read, setRead] = useState<{ detail: LoopxGoalDetail | null; error: string | null; loading: boolean }>(() => ({
    detail: peekGoalDetail(token, goalId),
    error: null,
    loading: true,
  }));
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const cached = peekGoalDetail(token, goalId);
    setRead(prev => ({
      detail: cached ?? (prev.detail?.goalId === goalId ? prev.detail : null),
      error: null,
      loading: true,
    }));
    void fetchGoalDetail(token, goalId, { signal: controller.signal }).then(
      detail => { if (active) setRead({ detail, error: null, loading: false }); },
      cause => {
        if (active && !controller.signal.aborted) {
          setRead(prev => ({
            detail: prev.detail?.goalId === goalId ? prev.detail : cached,
            error: failureLabel(loopxFailureOf(cause)),
            loading: false,
          }));
        }
      },
    );
    return () => { active = false; controller.abort(); };
  }, [token, goalId, revision]);
  const detail = read.detail;
  if (!detail && read.error && !goal) {
    return <p className="goal-failure" role="alert">{read.error} <button type="button" className="ghost" onClick={() => setRevision(value => value + 1)}>{t('common.retry')}</button></p>;
  }
  if (!detail && !goal) return <p className="goal-empty" role="status">{t('common.loading')}</p>;
  const observation = detail ? detail.hostTurns : (goal?.hostTurns ?? null);
  const openTurns = observation?.threads.filter(row => row.state === 'turn_open').length ?? 0;
  const soonestMonitor = detail?.monitors[0] ?? null;
  const nextWakeText = soonestMonitor?.nextDueAt
    ? (Date.parse(soonestMonitor.nextDueAt) <= Date.now()
        ? `${t('loopx.monitors.dueNow')} · ${formatDateTime(soonestMonitor.nextDueAt)}`
        : formatDateTime(soonestMonitor.nextDueAt))
    : t('loopx.monitors.unscheduled');
  return <div className="goal-detail-overview">
    {!compactOverview?.hideStatus && <p>{statusWord(detail?.status ?? goal?.status ?? 'unknown')}</p>}
    {!compactOverview?.hideObjective && goal?.objective && <p className="goal-detail-objective">{goal.objective}</p>}
    {detail && !compactOverview?.hideTodoProgress && <p>{t('loopx.overview.todoProgress', detail.userTodos.done + detail.agentTodos.done, detail.userTodos.total + detail.agentTodos.total)}</p>}
    {detail && detail.monitors.length > 0 && (
      <p className="goal-detail-monitors">
        {t('loopx.monitors.summaryLine', detail.monitors.length, nextWakeText)}
        {soonestMonitor?.cadence ? ` · ${soonestMonitor.cadence}` : ''}
      </p>
    )}
    {detail?.channel?.configured && detail.channel.targetRef && (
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
    </details> : detail ? <p>{t('loopx.hostTurns.unavailable')}</p> : null}
    {detail?.recommendedAction && <p className="goal-detail-recommendation">{detail.recommendedAction}</p>}
    {!detail && read.loading && <p className="goal-empty" role="status">{t('common.loading')}</p>}
    {read.error && <p className="goal-failure" role="alert">{read.error} <button type="button" className="ghost" onClick={() => setRevision(value => value + 1)}>{t('common.retry')}</button></p>}
    {detail && <button type="button" className="ghost" onClick={() => setRevision(value => value + 1)}>{t('loopx.goal.refresh')}</button>}
  </div>;
}

/** Shared in-place Goal details; an unbound Core Goal is a read-only reader. */
export function GoalDetails({ token, goalId, goal, threads, refreshKey = 0, onBrowseFiles, onOpenConversation, directReader, section = null, reportId = null, onSelectReport, onChanged, compactOverview }: {
  token?: string; goalId: string; goal?: LoopxGoal; threads: Thread[]; refreshKey?: number;
  onBrowseFiles: (threadId: string) => void; onOpenConversation?: () => void;
  directReader?: boolean;
  /** The section a link named, open from the start. */
  section?: GoalSection | null;
  reportId?: string | null;
  onSelectReport?: (todoId: string | null) => void;
  onChanged?: () => void;
  /** Suppress overview lines already shown in a surrounding sidebar header/summary. */
  compactOverview?: { hideStatus?: boolean; hideObjective?: boolean; hideTodoProgress?: boolean };
}) {
  const bound = goalConversation(goalId, threads);
  const [localRefresh, setLocalRefresh] = useState(0);
  const [selectedReportId, setSelectedReportId] = useState<string | null>(reportId ?? null);
  const [reportsFocused, setReportsFocused] = useState(section === 'reports' || Boolean(reportId));
  const [activeSection, setActiveSection] = useState<GoalSection | 'controller-profile'>(reportId ? 'reports' : section ?? 'conversations');
  const [conversationsMounted, setConversationsMounted] = useState(
    () => (reportId ? 'reports' : section ?? 'conversations') === 'conversations',
  );
  const [reportOpenNonce, setReportOpenNonce] = useState(0);
  useEffect(() => {
    const initialSection = reportId ? 'reports' : section ?? 'conversations';
    setSelectedReportId(reportId ?? null);
    setActiveSection(initialSection);
    setConversationsMounted(initialSection === 'conversations');
    if (section === 'reports' || reportId) setReportsFocused(true);
  }, [goalId, section, reportId]);
  const handleMutated = () => {
    setLocalRefresh(v => v + 1);
    onChanged?.();
  };
  const showControllerProfile = Boolean(bound?.loopx && (bound.agent === 'codex' || bound.loopx.goalAgentId === 'codex'));
  const sections: { id: GoalSection | 'controller-profile'; label: string; open: boolean; body: ReactNode }[] = [
    { id: 'overview', label: t('loopx.tabOverview'), open: section === 'overview', body: (
      <GoalOverviewRead token={token} goalId={goalId} goal={goal} compactOverview={compactOverview} />
    ) },
    ...(showControllerProfile && bound?.loopx ? [{
      id: 'controller-profile' as const,
      label: t('loopx.controller.profile.title'),
      open: false,
      body: <GoalControllerProfile key={bound.id} token={token} goalId={goalId} threadId={bound.id} writable={bound.loopx.permission === 'workspace_auto'} />,
    }] : []),
    { id: 'tasks', label: t('loopx.tabTasks'), open: section === 'tasks', body: (
      <GoalTasks token={token} goalId={goalId} refreshKey={refreshKey + localRefresh} readOnly={!bound} allowMonitorRunNow={Boolean(token) && goal?.activationState !== 'stopped'} onOpenReport={todoId => { setSelectedReportId(todoId); setReportsFocused(true); setActiveSection('reports'); setReportOpenNonce(n => n + 1); onSelectReport?.(todoId); }} onChanged={handleMutated} />
    ) },
    { id: 'conversations', label: t('loopx.original.title'), open: section === 'conversations', body: (
      <OriginalConversations directReader={directReader} binding={bound?.loopx} key={goalId} token={token} goalId={goalId} agents={goal?.registeredAgents} />
    ) },
    { id: 'files', label: t('loopx.tabFiles'), open: section === 'files', body: (
      <GoalFiles token={token} goalId={goalId} threads={threads} onBrowse={onBrowseFiles} onOpenConversations={bound ? onOpenConversation : undefined} />
    ) },
    { id: 'acceptance', label: t('loopx.accept.title'), open: section === 'acceptance', body: (
      goal ? <GoalAcceptance token={token} goal={goal} readOnly={!bound} /> : <p className="goal-empty" role="status">{t('loopx.goal.stateUnavailable')}</p>
    ) },
    { id: 'research', label: t('loopx.tabResearch'), open: section === 'research', body: (
      <GoalResearch token={token} goalId={goalId} />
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
  const activePanel = sections.find(item => item.id === activeSection) ?? sections[0];
  const conversationsActive = activePanel?.id === 'conversations';
  return <div className="goal-details" data-goal-detail={goalId}>
    {directReader ? <>
      <nav className="managed-goal-sections" aria-label={t('loopx.tabs')}>
        {sections.map(item => <button type="button" key={item.id}
          aria-current={activePanel?.id === item.id ? 'page' : undefined}
          onClick={() => {
            if (item.id === 'conversations') setConversationsMounted(true);
            setActiveSection(item.id);
          }}>{item.label}</button>)}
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
          />
        </div>
      )}
      {!conversationsActive && activePanel?.body}
    </> : sections.map(item => <GoalDetailSection key={item.id} label={item.label} initiallyOpen={item.open}
      forceOpenSignal={item.id === 'reports' ? reportOpenNonce : 0}>{item.body}</GoalDetailSection>)}
  </div>;
}
