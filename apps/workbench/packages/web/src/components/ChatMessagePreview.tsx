import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { collapsedMessagePreview, turnResultSummary } from '../loopx/message-preview';

/** Share long-prompt disclosure between a live thread and its Core transcript. */
export function ChatMessagePreview({ text, children }: { text: string; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false);
  const preview = useMemo(() => text.length > 4000 ? collapsedMessagePreview(text) : null, [text]);
  if (preview === null) return <>{children}</>;
  return <>
    {expanded ? children : <div>{preview}</div>}
    <button type="button" className="ghost" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      {t(expanded ? 'common.collapse' : 'common.expandAll')}
    </button>
  </>;
}

/** Expand to the original bytes-as-text when inspecting a saved Turn result. */
export function TurnResultMessage({ text, children }: { text: string; children: ReactNode }) {
  const summary = useMemo(() => turnResultSummary(text), [text]);
  const [expanded, setExpanded] = useState(false);
  if (!summary) return <>{children}</>;
  return <>
    <div className="markdown"><p>{summary}</p></div>
    <details className="turn-result-source" onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>{t('loopx.original.resultSource')}</summary>
      {expanded && <pre>{text}</pre>}
    </details>
  </>;
}
