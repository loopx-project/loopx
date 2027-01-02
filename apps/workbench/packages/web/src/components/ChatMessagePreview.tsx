import { useMemo, useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { collapsedMessagePreview, parseTurnResult, type KnownTurnResultKind } from '../loopx/message-preview';
import { EntityMarkdown } from './EntityMarkdown';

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

function turnResultStatusTone(kind: KnownTurnResultKind | null): 'done' | 'attention' | 'error' | 'muted' {
  if (kind === 'validated_completion' || kind === 'validated_progress') return 'done';
  if (kind === 'user_action_required' || kind === 'repair_required') return 'attention';
  if (kind === 'iteration_failed') return 'error';
  return 'muted';
}

function turnResultStatusLabel(kind: KnownTurnResultKind | null, rawKind: string): string {
  switch (kind) {
    case 'validated_progress': return t('loopx.turnResult.kind.validated_progress');
    case 'validated_completion': return t('loopx.turnResult.kind.validated_completion');
    case 'replan_required': return t('loopx.turnResult.kind.replan_required');
    case 'repair_required': return t('loopx.turnResult.kind.repair_required');
    case 'user_action_required': return t('loopx.turnResult.kind.user_action_required');
    case 'wait': return t('loopx.turnResult.kind.wait');
    case 'iteration_failed': return t('loopx.turnResult.kind.iteration_failed');
    default: return rawKind;
  }
}

/** Expand to the original bytes-as-text when inspecting a saved Turn result. */
export function TurnResultMessage({ text, children }: { text: string; children: ReactNode }) {
  const parsed = useMemo(() => parseTurnResult(text), [text]);
  const [expanded, setExpanded] = useState(false);
  if (!parsed) return <>{children}</>;
  const tone = turnResultStatusTone(parsed.knownKind);
  const statusLabel = turnResultStatusLabel(parsed.knownKind, parsed.resultKind);
  const nextLabel = parsed.knownKind === 'user_action_required'
    ? t('loopx.turnResult.actionNeeded')
    : t('loopx.turnResult.nextStep');
  return <div className="turn-result-card" data-testid="turn-result-card" data-result-kind={parsed.resultKind}>
    <div className="turn-result-head">
      <span className={`turn-result-status is-${tone}`} data-testid="turn-result-status">
        <span className="turn-result-dot" aria-hidden="true" />
        <span>{statusLabel}</span>
      </span>
    </div>
    {parsed.summary && (
      <EntityMarkdown className="markdown original-answer turn-result-summary" text={parsed.summary} />
    )}
    {parsed.workEvidence.length > 0 && (
      <div className="turn-result-section" data-testid="turn-result-evidence">
        <div className="turn-result-label">{t('loopx.turnResult.evidence')}</div>
        <ul className="turn-result-list">
          {parsed.workEvidence.map((item, idx) => (
            <li key={idx}><EntityMarkdown className="markdown turn-result-item" text={item} /></li>
          ))}
        </ul>
      </div>
    )}
    {parsed.nextAction && (
      <div className={`turn-result-next-block${parsed.knownKind === 'user_action_required' ? ' is-attention' : ''}`} data-testid="turn-result-next">
        <div className="turn-result-label">{nextLabel}</div>
        <EntityMarkdown className="markdown turn-result-next-body" text={parsed.nextAction} />
      </div>
    )}
    <details className="turn-result-source" onToggle={event => setExpanded(event.currentTarget.open)}>
      <summary>{t('loopx.original.resultSource')}</summary>
      {expanded && <pre>{text}</pre>}
    </details>
  </div>;
}
