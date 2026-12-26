import { useState } from 'react';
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

const RECENT_CHATS = 4;
type ListProps = GoalConversationActions & { conversations: Thread[]; goalId: string; goalTitle?: string };

/** Both readers receive the same newest-first list from goalConversations. */
export function GoalConversationsList({ conversations = [], ...props }: Omit<ListProps, 'conversations'> & { conversations?: Thread[] }) {
  if (conversations.length < 2) return null;
  return <ConversationPicker key={props.goalId} {...props} conversations={conversations} />;
}

function ConversationPicker({ conversations, goalId, goalTitle, agents, onSelectConversation, onNewConversation }: ListProps) {
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState(false);
  const term = query.trim().toLowerCase();
  const rows = conversations.map(thread => ({
    thread,
    agent: agents?.find(item => item.id === thread.agent),
    title: sanitizeSidebarTitle(thread.title, { goalTitle, goalId }),
  }));
  const compact = rows.filter(({ thread }, i) => i < RECENT_CHATS || thread.waiting || thread.status === 'running');
  const hidden = rows.length - compact.length;
  const shown = term
    ? rows.filter(({ title, agent, thread }) => [title, agent?.label ?? thread.agent].some(value => value.toLowerCase().includes(term)))
    : expanded ? rows : compact;
  const now = Date.now();
  return <section className="gs-card gs-conversations" data-testid="goal-conversations-switcher">
    <header>
      <h3>{t('loopx.goal.conversations', conversations.length)}</h3>
      {onNewConversation && <button type="button" onClick={onNewConversation}>
        <IconPlus size={14} />{t('loopx.goal.newChat')}
      </button>}
    </header>
    {(rows.length > RECENT_CHATS || query) && <input type="search" value={query}
      aria-label={t('loopx.goal.findChat')} placeholder={t('loopx.goal.findChat')}
      onChange={event => setQuery(event.target.value)} />}
    {shown.length === 0 && <p className="gs-meta" role="status">{t('common.noMatch')}</p>}
    {shown.map(({ thread, title, agent }) => {
      const at = thread.updatedAt || thread.createdAt;
      const state = thread.waiting ? 'waiting' : thread.status === 'running' ? 'running' : null;
      return <button key={thread.id} type="button" title={title} disabled={!onSelectConversation}
        onClick={() => onSelectConversation?.(thread)}>
        {agent?.icon && <span role="img" aria-label={agent.label}><AgentMark path={agent.icon} size={15} /></span>}
        <span className="gs-conversation-title">{title}</span>
        {term && <span className="gs-conversation-agent">{agent?.label ?? thread.agent}</span>}
        {state && <span className={`thread-row-dot is-${state}`} role="img"
          aria-label={t(state === 'waiting' ? 'sidebar.statusGroup.need' : 'sidebar.statusGroup.working')} />}
        <time dateTime={at}>{timeAgo(at, now)}</time>
      </button>;
    })}
    {!term && hidden > 0 && <button type="button" className="gs-conversations-more"
      aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
      {expanded ? t('overview.showLess') : t('overview.showMore', hidden)}
    </button>}
  </section>;
}
