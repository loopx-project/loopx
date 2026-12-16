import { createContext, useContext, useState } from 'react';
import { safeSurfaceUrl } from '../a2ui/goal-surface';
import { t } from '../i18n';
import type { GoalInlineTurnArtifact } from '../loopx/goal-loop-turn';
import type { Task } from '../loopx/tasks';
import { IconArrowRight, IconExternal, IconSideChat } from './icons';

export const GoalItemActions = createContext<{
  discuss: (prefix: string) => void;
  openFile?: (path: string) => Promise<void>;
} | null>(null);

type Subject = { task: Pick<Task, 'title' | 'state' | 'role'> } | { turn: { title: string; turnNumber: number } } | { next: string } | { delivery: string; status: string };

export function DiscussItem(subject: Subject & { inline?: boolean }) {
  const actions = useContext(GoalItemActions);
  if (!actions) return null;
  const discuss = () => {
    const title = ('task' in subject ? subject.task.title : 'turn' in subject ? subject.turn.title : 'delivery' in subject ? subject.delivery : subject.next)
      .trim().replace(/\s+/g, ' ');
    const label = title.length > 100 ? Array.from(title).slice(0, 99).join('') + '…' : title;
    if ('task' in subject) {
      const { role, state } = subject.task;
      actions.discuss(t('loopx.tasks.about', label, role === 'user' && state === 'open'
        ? t('loopx.tasks.needsYou') : t(`loopx.tasks.state.${state}`)));
    } else if ('turn' in subject) {
      actions.discuss(subject.turn.turnNumber > 0 ? t('turns.about', subject.turn.turnNumber, label)
        : t('loopx.tasks.about', label, t('turns.dispatch')));
    } else if ('delivery' in subject) {
      actions.discuss(t('loopx.tasks.about', label, subject.status));
    } else actions.discuss(t('loopx.tasks.next', label));
  };
  return <button type="button" className="goal-discuss" onClick={discuss}>
    {!subject.inline && <IconSideChat size={15} />}{t('loopx.tasks.discuss')}{subject.inline && <IconArrowRight size={15} />}
  </button>;
}

export function GoalArtifact({ item, onOpenFile }: { item: GoalInlineTurnArtifact; onOpenFile?: (path: string) => Promise<void> }) {
  const [failed, setFailed] = useState(false);
  const href = item.href?.trim();
  if (href && (item.kind === 'file' || item.kind === 'screenshot') && !/^https?:\/\//i.test(href)) {
    if (!onOpenFile || /^(?:[a-z][\w+.-]*:|\/\/|\/api\/)/i.test(href)) return <span>{item.label}</span>;
    return <button type="button" onClick={() => { setFailed(false); void onOpenFile(href).catch(() => setFailed(true)); }}>
      {item.label} {failed ? t('common.retry') : <IconExternal size={12} />}</button>;
  }
  const url = safeSurfaceUrl(href);
  return url ? <a href={url} target="_blank" rel="noopener noreferrer">{item.label}<IconExternal size={12} /></a> : <span>{item.label}</span>;
}
