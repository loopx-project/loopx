import { useEffect, useMemo, useRef, useState } from 'react';
import type { Api, Thread } from '../api';
import { safeSurfaceUrl } from '../a2ui/goal-surface';
import { t } from '../i18n';
import { buildGoalsDirectory, type GoalsDirectoryItem } from '../loopx/goals-page';
import type { GoalSection } from '../loopx/goal-navigation';
import type { GoalInlineTurnsResponse } from '../loopx/goal-loop-turn';
import { failureLabel } from '../loopx/status';
import type { useLoopxStatus } from '../loopx/use-status';
import { createPluginBridge, pluginFilePath, type usePluginEmbed } from '../plugin-embed';
import { TurnGate } from './GoalInlineTurns';
import type { GoalTurns } from './GoalLoopTurnStrip';
import { LoopCycleIcon } from './LoopCycleIcon';
import { IconArrowLeft, IconArrowRight, IconExternal, IconFolder, IconFolders, IconPlus, IconQuote } from './icons';

interface Props {
  embed: ReturnType<typeof usePluginEmbed>;
  api: Api;
  read: ReturnType<typeof useLoopxStatus>;
  threads: Thread[];
  directory: boolean;
  goalId: string | null;
  section: GoalSection;
  control: GoalTurns;
  onBack: () => void;
  onNew: (cwd?: string) => void;
  onGoal: (id: string, section: GoalSection) => void;
  onChat: (id: string, thread: Thread) => void;
  onFile: (thread: Thread, path: string) => void;
}

function root(path: string) {
  return path.replaceAll('\\', '/').replace(/\/+$/, '') || '/';
}

function matches(thread: Thread, cwd: string) {
  return [thread.loopx?.workspace, thread.cwd, thread.cwdReal, thread.worktree?.of, thread.worktree?.ofReal]
    .some(path => path && root(path) === root(cwd));
}

function summary(response: GoalInlineTurnsResponse, goalId: string) {
  if (!response.ok || response.goalId !== goalId || response.execution.goalId !== goalId ||
    !['autonomous', 'co_create'].includes(response.execution.mode) || !Array.isArray(response.turns)) throw new Error();
  const last = response.turns.at(-1);
  const gate = response.turns.find(turn => turn.status === 'needs_user' && turn.gate)?.gate;
  const artifacts = last?.artifacts ?? [];
  const file = artifacts.find(item => (item.kind === 'file' || item.kind === 'screenshot') && pluginFilePath(item.href));
  const pr = artifacts.find(item => (item.kind === 'pr' || !item.kind) && safeSurfaceUrl(item.href));
  return { mode: response.execution.mode, budget: response.budget, gate, file, pr,
    result: last?.evidenceSummary || last?.title };
}

// Enrich only the filtered directory. Keep the lightweight status usable while the
// bounded reads run, and never let an old workspace's response update a new one.
function useSummaries(api: Api, rows: GoalsDirectoryItem[], refresh: number) {
  const [data, setData] = useState(new Map<string, ReturnType<typeof summary> | null>());
  const container = useRef<HTMLDivElement>(null);
  const ids = rows.map(item => item.goal.goalId).join('\0');
  useEffect(() => {
    if (!ids) return;
    const controller = new AbortController();
    const queue: string[] = [];
    let running = 0;
    const drain = () => {
      while (running < 3 && queue.length && !controller.signal.aborted) {
        const id = queue.shift()!;
        running++;
        void api.goalInlineTurns(id, controller.signal).then(value => summary(value, id)).catch(() => null).then(result => {
          if (controller.signal.aborted) return;
          setData(previous => new Map(previous).set(id, result));
          running--;
          drain();
        });
      }
    };
    const visible = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        visible?.unobserve(entry.target);
        queue.push((entry.target as HTMLElement).dataset.goalId!);
      }
      drain();
    });
    if (visible) container.current?.querySelectorAll('[data-goal-id]').forEach(node => visible.observe(node));
    else { queue.push(...ids.split('\0')); drain(); }
    return () => { visible?.disconnect(); controller.abort(); };
  }, [api, ids, refresh]);
  return { container, data };
}

function card(item: GoalsDirectoryItem, info?: ReturnType<typeof summary> | null) {
  const { goal, boundThread: thread, attention } = item;
  const contract = goal.acceptance?.goalId === goal.goalId ? goal.acceptance.contract : null;
  const treeGate = contract?.acceptanceTree?.pendingOwnerGate;
  const needs = item.needsYou || treeGate || info?.gate || thread?.waiting;
  // A finished turn, a full todo meter or a stopped Goal alone is not completion.
  const done = !needs && [goal.status, goal.lifecyclePhase, contract?.lifecycleState]
    .some(value => value === 'completed' || value === 'done' || value === 'accepted');
  const group: 'needs' | 'history' | 'running' = needs ? 'needs' : done || item.isPaused ? 'history' : 'running';
  const reason = treeGate?.reason || info?.gate?.prompt || attention?.topTodo?.text || attention?.nextAction || attention?.recommendedAction;
  const line = (needs && reason) || info?.result || thread?.report?.note || item.summary;
  const progress = info?.budget?.totalTodos ? { done: info.budget.completedTodos, total: info.budget.totalTodos } : item.progress;
  return { item, info, group, done, line, progress, gate: treeGate || info?.gate };
}

function Directory({ api, read, rows, create, onGoal, onChat, onFile, embed }: Props & {
  rows: GoalsDirectoryItem[]; create: () => void;
}) {
  const { container, data } = useSummaries(api, rows, read.at);
  if (api.demo) return <button type="button" className="plugin-empty" onClick={create}>{t('connect.connect')}</button>;
  if (read.failure) return <div className="plugin-empty" role="alert">{failureLabel(read.failure)}
    <button className="ghost" type="button" onClick={read.reload}>{t('common.retry')}</button></div>;
  if (!read.status) return <p className="plugin-empty" role="status">{t('common.loading')}</p>;
  if (!rows.length) return <button type="button" className="plugin-empty" onClick={create}>
    <IconPlus size={16} />{t(embed.cwd ? 'pluginEmbed.empty' : 'pluginEmbed.create')}</button>;
  const cards = rows.map(item => card(item, data.get(item.goal.goalId)));
  const needs = cards.filter(row => row.group === 'needs');
  const running = cards.filter(row => row.group === 'running');
  const history = cards.filter(row => row.group === 'history');
  return <div className="plugin-cockpit" ref={container}>
    <div className="plugin-counts">
      <span>{t('pluginEmbed.pending')} <b>{needs.length}</b></span>
      <span>{t('pluginEmbed.running')} <b>{running.length}</b></span>
      <span>{t('pluginEmbed.done')} <b>{history.filter(row => row.done).length}</b></span>
    </div>
    {[needs, running, history].map(group => group.length > 0 && <section key={group[0].group} data-group={group[0].group}>
      <h2>{t(`pluginEmbed.${group[0].group}`)}</h2>
      <div className="plugin-grid">{group.map(({ item, group, done, info, line, progress, gate }) => {
        const { goal: { goalId }, title, boundThread: thread } = item;
        const file = info?.file;
        const pr = info?.pr;
        return <article key={goalId} className="plugin-card" data-goal-id={goalId}>
          <button className="plugin-read" type="button" onClick={() => onGoal(goalId, 'overview')}>
            <span className="plugin-title"><strong title={title}>{title}</strong>
              {item.isPaused && !done ? <small>{t('loopx.stoppedShort')}</small>
                : info && group !== 'history' && <small>{t(`turns.${info.mode}`)}</small>}
            </span>
            {line && <span className="plugin-line" title={line}>{line}</span>}
            {progress && progress.total > 0 && <span className="plugin-progress">
              <progress value={progress.done} max={progress.total} aria-label={t('loopx.tabTasks')} />
              {progress.done}/{progress.total}</span>}
          </button>
          {info === null && <button type="button" className="plugin-retry" onClick={read.reload}>{t('turns.readFailed')} · {t('common.retry')}</button>}
          {pr && <a href={safeSurfaceUrl(pr.href)!} target="_blank" rel="noopener noreferrer">{pr.label}<IconExternal size={12} /></a>}
          {file?.href && thread && <button type="button" onClick={() => {
            if (!embed.bridge.current?.openFile(file.href!, goalId)) onFile(thread, file.href!);
          }}><IconFolder size={14} />{file.label}</button>}
          {group === 'needs' && <button type="button" className="plugin-handle" onClick={() =>
            !gate && thread?.waiting ? onChat(goalId, thread) : onGoal(goalId, gate ? 'overview' : 'tasks')}>
            {t('pluginEmbed.handle')}<IconArrowRight size={14} /></button>}
        </article>;
      })}</div>
    </section>)}
  </div>;
}

export function PluginGoalCockpit(props: Props) {
  const { embed, read, threads, directory, goalId, section, control, onBack, onNew, onGoal, onChat } = props;
  const [all, setAll] = useState(false);
  const current = useRef(props);
  current.current = props;
  const { bridge, cwd } = embed;
  useEffect(() => {
    const host = createPluginBridge(window, path => {
      current.current.embed.setCwd(path);
      setAll(false);
      current.current.onBack();
    }, id => current.current.onGoal(id, 'overview'));
    bridge.current = host;
    return () => { host.dispose(); bridge.current = undefined; };
  }, [bridge]);
  useEffect(() => { bridge.current?.ready(goalId); }, [bridge, goalId]);

  const rows = useMemo(() => {
    if (!read.status) return [];
    const scoped = directory && cwd && !all;
    const bindings = scoped ? threads.filter(thread => matches(thread, cwd)) : threads;
    return buildGoalsDirectory(read.status.goals, read.status.attention, bindings)
      .filter(item => !scoped || item.boundThread);
  }, [read.status, threads, cwd, all, directory]);
  const item = rows.find(row => row.goal.goalId === goalId);
  const chat = () => {
    if (!goalId) return;
    if (item?.boundThread) onChat(goalId, item.boundThread);
    else onGoal(goalId, 'conversations');
  };
  const latest = section === 'overview' && control.feed?.goalId === goalId ? control.turns.at(-1)?.evidenceSummary : null;
  const create = () => onNew(cwd ?? undefined);
  const exit = embed.canExitToFull && <button type="button" aria-label={t('pluginEmbed.full')}
    title={t('pluginEmbed.full')} onClick={embed.exit}><IconExternal size={17} /></button>;
  if (directory) return <>
    <header className="plugin-bar">
      <strong><LoopCycleIcon size={22} />{t('app.name')}</strong>
      <button type="button" className="plugin-scope" disabled={!cwd} aria-pressed={!!cwd && !all}
        title={t(all ? 'pluginEmbed.current' : 'pluginEmbed.all')} onClick={() => setAll(!all)}>
        {cwd && !all ? <IconFolder size={14} /> : <IconFolders size={14} />}
        <span>{cwd && !all ? root(cwd).split('/').pop() || '/' : t('pluginEmbed.all')}</span>
      </button>
      <button type="button" className="plugin-new" onClick={create}><IconPlus size={15} />{t('pluginEmbed.new')}</button>
      {exit}
    </header>
    <Directory key={all ? 'all' : cwd} {...props} rows={rows} create={create} />
  </>;
  return <>
    <header className="plugin-bar">
      <button type="button" onClick={onBack}><IconArrowLeft size={15} />{t('pluginEmbed.back')}</button>
      <strong>{item?.title || goalId || t('pluginEmbed.create')}</strong>
      {exit}
    </header>
    {goalId && <nav className="plugin-tabs" aria-label={t('loopx.tabs')}>
      <button type="button" aria-pressed={section === 'overview'} onClick={() => onGoal(goalId, 'overview')}>{t('pluginEmbed.overview')}</button>
      <button type="button" aria-pressed={section === 'tasks'} onClick={() => onGoal(goalId, 'tasks')}>{t('loopx.tabTasks')}</button>
      <button type="button" aria-pressed={section === 'conversations'} onClick={chat}>{t('loopx.tabConversations')}</button>
      {section !== 'conversations' && <button type="button" onClick={event => {
        const task = event.currentTarget.closest('main')?.querySelector<HTMLElement>('[data-inspector-todo], .goal-task.is-expanded');
        bridge.current?.discuss(goalId, task?.dataset.inspectorTodo ?? task?.dataset.taskId, chat);
      }}><IconQuote size={14} />{t('pluginEmbed.discuss')}</button>}
    </nav>}
    {latest && !control.gate && <p className="plugin-result" title={latest}>{latest}</p>}
    {section === 'overview' && control.gate && control.feed.goalId === goalId && <div className="turn-stack"><TurnGate key={control.gate.gate?.gateId}
      item={control.gate} control={control} onOpenChildThread={id => {
        const child = threads.find(t => t.id === id);
        if (child) onChat(control.feed.goalId, child);
        else void control.feed.api.thread(id).then(thread => {
          if (current.current.goalId === goalId && current.current.control.feed === control.feed) onChat(control.feed.goalId, thread);
        }).catch(() => void control.feed.refresh());
      }} /></div>}
  </>;
}
