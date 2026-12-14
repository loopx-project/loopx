import type { Thread } from '../api';
import { t } from '../i18n';
import { timeAgo } from '../sessions';
import { sanitizeSidebarTitle } from '../sidebar';
import type { AgentMarkInfo } from '../thread-cache';
import { AgentMark, IconPlus } from './icons';

export interface GoalConversationActions {
  agents?: readonly AgentMarkInfo[] | null;
  onSelectConversation?: (thread: Thread) => void;
  onNewConversation?: () => void;
}

/** Both readers receive the same newest-first list from goalConversations. */
export function GoalConversationsList({ conversations = [], goalId, goalTitle, agents, onSelectConversation, onNewConversation }:
  GoalConversationActions & { conversations?: Thread[]; goalId: string; goalTitle?: string }) {
  if (conversations.length < 2) return null;
  const now = Date.now();
  return <section className="gs-card gs-conversations" data-testid="goal-conversations-switcher">
    <header>
      <h3>{t('loopx.goal.conversations', conversations.length)}</h3>
      {onNewConversation && <button type="button" onClick={onNewConversation}>
        <IconPlus size={14} />{t('loopx.goal.newChat')}
      </button>}
    </header>
    {conversations.map(thread => {
      const agent = agents?.find(item => item.id === thread.agent);
      const at = thread.updatedAt || thread.createdAt;
      const title = sanitizeSidebarTitle(thread.title, { goalTitle, goalId });
      const state = thread.waiting ? 'waiting' : thread.status === 'running' ? 'running' : null;
      return <button key={thread.id} type="button" title={title} disabled={!onSelectConversation}
        onClick={() => onSelectConversation?.(thread)}>
        {agent?.icon && <span role="img" aria-label={agent.label}><AgentMark path={agent.icon} size={15} /></span>}
        <span className="gs-conversation-title">{title}</span>
        {state && <span className={`thread-row-dot is-${state}`} role="img"
          aria-label={t(state === 'waiting' ? 'sidebar.statusGroup.need' : 'sidebar.statusGroup.working')} />}
        <time dateTime={at}>{timeAgo(at, now)}</time>
      </button>;
    })}
  </section>;
}
