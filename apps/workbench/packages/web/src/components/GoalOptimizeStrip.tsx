import { useCallback, useEffect, useRef, useState } from 'react';
import { locale, t } from '../i18n';
import type { GoalDraftInput, GoalDraftResult } from '../loopx/goal-draft';

/** The trigger only appears once the rough request is long enough to optimize. */
export const OPTIMIZE_MIN_CHARS = 6;

export type GoalOptimizePhase = 'idle' | 'loading' | 'ready' | 'error';

export interface GoalOptimizeApi {
  goalDraft(input: GoalDraftInput, signal?: AbortSignal): Promise<GoalDraftResult>;
}

/** Clean plain-text Goal the user can launch through the ordinary send path or edit first. */
export function formatOptimizedGoal(result: GoalDraftResult): string {
  const sep = locale() === 'zh' ? '：' : ': ';
  return [
    `${t('goalOptimize.objective')}${sep}${result.objective.trim()}`,
    `${t('goalOptimize.completion')}${sep}${result.completion.trim()}`,
    `${t('goalOptimize.boundary')}${sep}${result.boundary.trim()}`,
  ].join('\n');
}

export interface UseGoalOptimizeOptions {
  api?: GoalOptimizeApi;
  cwd?: string | null;
  text: string;
  replaceText: (text: string) => void;
  focusTextarea?: () => void;
  launch: (text: string) => void;
  /** Draft identity: host / view / key changes cancel an in-flight optimization. */
  scope?: string | number;
}

export interface GoalOptimizeController {
  visible: boolean;
  busy: boolean;
  phase: GoalOptimizePhase;
  result: GoalDraftResult | null;
  error: string | null;
  toggle: () => void;
  retry: () => void;
  dismiss: () => void;
  accept: () => void;
  fill: () => void;
  undo: () => void;
}

/**
 * Owns the inline optimize request: an AbortController per run, a generation counter so stale
 * replies after cancel / unmount / host switch never touch state, and the exact pre-optimization
 * text for undo. User text is never overwritten until an explicit fill/accept.
 */
export function useGoalOptimize(options: UseGoalOptimizeOptions): GoalOptimizeController {
  const { api, cwd, text, replaceText, focusTextarea, launch, scope } = options;
  const [phase, setPhase] = useState<GoalOptimizePhase>('idle');
  const [result, setResult] = useState<GoalDraftResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [backup, setBackup] = useState('');
  const seqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const scopeRef = useRef(scope);
  const textRef = useRef(text);
  textRef.current = text;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      seqRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, []);

  const cancel = useCallback((reset = true) => {
    seqRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    if (reset && mountedRef.current) { setPhase('idle'); setError(null); }
  }, []);

  // Switching host/view/draft key: drop the old answer and cancel its model call.
  useEffect(() => {
    if (scopeRef.current === scope) return;
    scopeRef.current = scope;
    cancel(true);
    setResult(null);
  }, [scope, cancel]);

  // Clearing the draft while a request is running cancels it; the box keeps its text.
  const trimmedLength = text.trim().length;
  useEffect(() => {
    if (phase === 'loading' && trimmedLength < OPTIMIZE_MIN_CHARS) cancel(true);
  }, [phase, trimmedLength, cancel]);

  const run = useCallback(async () => {
    const requestText = textRef.current.trim();
    if (!api || requestText.length < OPTIMIZE_MIN_CHARS) return;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const seq = seqRef.current + 1;
    seqRef.current = seq;
    setBackup(textRef.current);
    setError(null);
    setResult(null);
    setPhase('loading');
    try {
      const res = await api.goalDraft({ cwd: cwd ?? undefined, draft: { objective: requestText }, source: { freeform: true } }, controller.signal);
      if (seq !== seqRef.current || !mountedRef.current) return;
      if (!res || typeof res.objective !== 'string' || !res.objective.trim()) throw new Error('empty draft');
      setResult(res);
      setPhase('ready');
    } catch (caught) {
      if (seq !== seqRef.current || !mountedRef.current) return;
      if (controller.signal.aborted || (caught instanceof DOMException && caught.name === 'AbortError')) {
        setPhase('idle');
        return;
      }
      setError(t('goalOptimize.failed'));
      setPhase('error');
    } finally {
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }, [api, cwd]);

  const toggle = useCallback(() => {
    if (phase === 'loading') cancel(true);
    else void run();
  }, [phase, run, cancel]);

  const dismiss = useCallback(() => {
    if (phase === 'loading') cancel(true);
    if (mountedRef.current) { setPhase('idle'); setError(null); setResult(null); }
  }, [phase, cancel]);

  const accept = useCallback(() => {
    if (!result) return;
    const formatted = formatOptimizedGoal(result);
    seqRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    setPhase('idle'); setResult(null); setError(null);
    launch(formatted);
  }, [result, launch]);

  const fill = useCallback(() => {
    if (!result) return;
    replaceText(formatOptimizedGoal(result));
    setPhase('idle'); setResult(null);
    focusTextarea?.();
  }, [result, replaceText, focusTextarea]);

  const undo = useCallback(() => {
    replaceText(backup);
    setPhase('idle'); setResult(null); setError(null);
    focusTextarea?.();
  }, [backup, replaceText, focusTextarea]);

  return {
    visible: Boolean(api) && (trimmedLength >= OPTIMIZE_MIN_CHARS || phase === 'loading'),
    busy: phase === 'loading',
    phase, result, error,
    toggle, retry: () => void run(), dismiss, accept, fill, undo,
  };
}

export function GoalOptimizeButton({ controller }: { controller: GoalOptimizeController }) {
  if (!controller.visible) return null;
  const busy = controller.busy;
  const label = busy ? t('goalOptimize.stop') : t('goalOptimize.aria');
  return (
    <button
      type="button"
      className={`goal-optimize-btn${busy ? ' busy' : ''}`}
      aria-busy={busy}
      aria-label={label}
      title={label}
      onClick={controller.toggle}
    >
      {busy ? <span className="goal-optimize-spinner" aria-hidden="true" /> : <span className="goal-optimize-spark" aria-hidden="true">✨</span>}
      <span className="goal-optimize-label">{busy ? t('goalOptimize.busy') : t('goalOptimize.button')}</span>
    </button>
  );
}

export function GoalOptimizeStrip({ result, onAccept, onFill, onUndo }: {
  result: GoalDraftResult;
  onAccept: () => void;
  onFill: () => void;
  onUndo: () => void;
}) {
  return (
    <div className="goal-optimize-strip" role="region" aria-label={t('goalOptimize.title')} data-generated-by={result.generatedBy}>
      <div className="goal-optimize-head">
        <span className={`goal-optimize-tag${result.generatedBy === 'rules' ? ' rules' : ''}`}>
          {result.generatedBy === 'rules' ? t('goalOptimize.rulesTag') : t('goalOptimize.aiTag')}
        </span>
      </div>
      <dl className="goal-optimize-fields">
        <div className="goal-optimize-field">
          <dt>{t('goalOptimize.objective')}</dt>
          <dd>{result.objective}</dd>
        </div>
        <div className="goal-optimize-field">
          <dt>{t('goalOptimize.completion')}</dt>
          <dd>{result.completion}</dd>
        </div>
        <div className="goal-optimize-field">
          <dt>{t('goalOptimize.boundary')}</dt>
          <dd>{result.boundary}</dd>
        </div>
      </dl>
      <div className="goal-optimize-actions">
        <button type="button" className="goal-optimize-primary" onClick={onAccept}>{t('goalOptimize.accept')}</button>
        <button type="button" className="goal-optimize-secondary" onClick={onFill}>{t('goalOptimize.fill')}</button>
        <button type="button" className="goal-optimize-undo" onClick={onUndo}>{t('goalOptimize.undo')}</button>
      </div>
    </div>
  );
}

export function GoalOptimizeNotice({ error, onRetry, onClose }: { error: string; onRetry: () => void; onClose: () => void }) {
  return (
    <div className="goal-optimize-notice" role="alert">
      <span className="goal-optimize-notice-text">{error}</span>
      <button type="button" className="goal-optimize-retry" onClick={onRetry}>{t('goalOptimize.retry')}</button>
      <button type="button" className="goal-optimize-close" aria-label={t('goalOptimize.close')} title={t('goalOptimize.close')} onClick={onClose}>×</button>
    </div>
  );
}
