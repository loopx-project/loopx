import { useCallback, useEffect, useRef, useState } from 'react';
import { AuthError } from '../api';
import { locale, t } from '../i18n';
import type { GoalDraftInput, GoalDraftResult } from '../loopx/goal-draft';

/** The trigger only appears once the rough request is long enough to optimize. */
export const OPTIMIZE_MIN_CHARS = 6;
/** Mirrors the daemon `LIMITS.text` guard so an over-long box never starts a deterministic 400 retry loop. */
export const OPTIMIZE_MAX_CHARS = 1500;

/**
 * Host gate for the inline optimize surface. It is only offered on the fresh main loop draft in a
 * writable, non-demo, non-voice session: read-only/link sessions and demo data cannot call the
 * daemon write path and would otherwise hit a guaranteed 403/error loop.
 */
export function goalOptimizeAvailable(gate: {
  selected?: unknown;
  draftMain?: unknown;
  draftTeam?: unknown;
  demo?: unknown;
  readOnlySession?: unknown;
  voiceActive?: unknown;
}): boolean {
  const { selected, draftMain, draftTeam, demo, readOnlySession, voiceActive } = gate;
  return !selected && Boolean(draftMain) && !draftTeam && !demo && !readOnlySession && !voiceActive;
}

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

/** Snapshot of the exact box text immediately before a fill, for the quiet undo chip. */
export interface FillUndoState {
  original: string;
  filled: string;
}

export interface UseGoalOptimizeOptions {
  api?: GoalOptimizeApi;
  cwd?: string | null;
  agent?: string | null;
  model?: string | null;
  text: string;
  replaceText: (text: string) => void;
  focusTextarea?: () => void;
  launch: (text: string) => void;
  /** Draft identity: host / view / key / cwd changes cancel an in-flight optimization. */
  scope?: string | number;
  /**
   * Whether the host's send gates currently allow a launch. Deliberately independent of the
   * textarea content: accept writes the formatted Goal into the box before sending.
   */
  acceptEnabled?: boolean;
}

export interface GoalOptimizeController {
  visible: boolean;
  /** True while a request, preview or error notice is on screen (drives Escape-to-dismiss). */
  active: boolean;
  busy: boolean;
  phase: GoalOptimizePhase;
  result: GoalDraftResult | null;
  error: string | null;
  /** False for deterministic 4xx / over-length failures: the notice hides Retry. */
  errorRetryable: boolean;
  fillUndo: FillUndoState | null;
  /** Whether a fill-undo chip is currently available (drives the single-layer render gate). */
  canUndoFill: boolean;
  canAccept: boolean;
  toggle: () => void;
  retry: () => void;
  dismiss: () => void;
  accept: () => void;
  fill: () => void;
  undoFill: () => void;
  dismissFillUndo: () => void;
}

/**
 * Owns the inline optimize request: an AbortController per run, a generation counter so stale
 * replies after cancel / unmount / host switch never touch state, and the exact pre-fill text for
 * undo. User text is never overwritten until an explicit fill/accept; leaving the strip only
 * dismisses the preview and can never erase edits typed while it was open.
 */
export function useGoalOptimize(options: UseGoalOptimizeOptions): GoalOptimizeController {
  const { api, cwd, agent, model, text, replaceText, focusTextarea, launch, scope, acceptEnabled = true } = options;
  const [phase, setPhase] = useState<GoalOptimizePhase>('idle');
  const [result, setResult] = useState<GoalDraftResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorRetryable, setErrorRetryable] = useState(true);
  const [fillUndo, setFillUndo] = useState<FillUndoState | null>(null);
  const seqRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const scopeRef = useRef(scope);
  const cwdRef = useRef(cwd);
  const textRef = useRef(text);
  textRef.current = text;
  const acceptEnabledRef = useRef(acceptEnabled);
  acceptEnabledRef.current = acceptEnabled;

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

  const resetAll = useCallback(() => {
    cancel(true);
    if (mountedRef.current) {
      setResult(null);
      setError(null);
      setErrorRetryable(true);
      setFillUndo(null);
    }
  }, [cancel]);

  // Switching host/view/draft key (scope): drop the old answer and cancel its model call, plus any
  // fill-undo snapshot, so a chip from another draft never restores text into this one.
  useEffect(() => {
    if (scopeRef.current === scope) return;
    scopeRef.current = scope;
    resetAll();
  }, [scope, resetAll]);

  // cwd changes even when the draft key stays the same (the fresh canvas allows switching folder):
  // the old answer was produced for the previous workspace and must not survive.
  useEffect(() => {
    if (cwdRef.current === cwd) return;
    cwdRef.current = cwd;
    resetAll();
  }, [cwd, resetAll]);

  // The optimize prop disappearing (read-only/demo/voice gate or leaving the canvas) cancels at once.
  useEffect(() => {
    if (!api) resetAll();
  }, [api, resetAll]);

  // Clearing the draft while a request is running cancels it; the box keeps its text.
  const trimmedLength = text.trim().length;
  useEffect(() => {
    if (phase === 'loading' && trimmedLength < OPTIMIZE_MIN_CHARS) cancel(true);
  }, [phase, trimmedLength, cancel]);

  const run = useCallback(async () => {
    const requestText = textRef.current.trim();
    if (!api || requestText.length < OPTIMIZE_MIN_CHARS) return;
    // Client-side guard matching the daemon LIMITS.text: a deterministic 400 must not retry forever.
    if (requestText.length > OPTIMIZE_MAX_CHARS) {
      controllerRef.current?.abort();
      controllerRef.current = null;
      seqRef.current += 1;
      // The tooLong notice is a new layer too: drop any fill-undo snapshot before returning so the
      // chip cannot survive alongside the error notice (single-layer invariant at state level).
      setFillUndo(null);
      setResult(null);
      setErrorRetryable(false);
      setError(t('goalOptimize.tooLong'));
      setPhase('error');
      return;
    }
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const seq = seqRef.current + 1;
    seqRef.current = seq;
    // Re-optimizing after fill-to-edit starts a fresh layer: drop the previous undo snapshot so
    // the undo chip can never stack on top of the new strip/notice (single-layer invariant).
    setFillUndo(null);
    setError(null);
    setErrorRetryable(true);
    setResult(null);
    setPhase('loading');
    try {
      const selectedAgent = agent?.trim();
      const selectedModel = model?.trim();
      const res = await api.goalDraft({
        cwd: cwd ?? undefined,
        ...(selectedAgent ? { agent: selectedAgent } : {}),
        ...(selectedModel ? { model: selectedModel } : {}),
        draft: { objective: requestText },
        source: { freeform: true },
      }, controller.signal);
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
      const status = typeof (caught as { status?: unknown } | null)?.status === 'number'
        ? (caught as { status: number }).status
        : 0;
      // AuthError (a 401) carries no `.status` and the real class never overrides `name` (so it is
      // still `'Error'`); instanceof against the real class is authoritative, with a name fallback
      // for test doubles / duplicated module copies.
      const authError = caught instanceof AuthError || (caught instanceof Error && caught.name === 'AuthError');
      // 4xx is deterministic: retrying cannot help (oversized text, validation, permission).
      const retryable = !authError && !(status >= 400 && status < 500);
      setErrorRetryable(retryable);
      setError(retryable ? t('goalOptimize.failed') : t('goalOptimize.rejected'));
      setPhase('error');
    } finally {
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }, [api, cwd, agent, model]);

  const toggle = useCallback(() => {
    if (phase === 'loading') cancel(true);
    else void run();
  }, [phase, run, cancel]);

  const dismiss = useCallback(() => {
    if (phase === 'loading') cancel(true);
    if (mountedRef.current) {
      setPhase('idle');
      setError(null);
      setErrorRetryable(true);
      setResult(null);
      setFillUndo(null);
    }
  }, [phase, cancel]);

  const accept = useCallback(() => {
    // The host gate is checked through a ref so a stale callback can never close the strip or
    // overwrite the draft when launching is impossible.
    if (!result || !acceptEnabledRef.current) return;
    const formatted = formatOptimizedGoal(result);
    seqRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
    setPhase('idle'); setResult(null); setError(null);
    launch(formatted);
  }, [result, launch]);

  const fill = useCallback(() => {
    if (!result) return;
    // Snapshot the exact text the box holds right now, including edits made after the run.
    const original = textRef.current;
    const filled = formatOptimizedGoal(result);
    replaceText(filled);
    setFillUndo({ original, filled });
    setPhase('idle'); setResult(null); setError(null);
    focusTextarea?.();
  }, [result, replaceText, focusTextarea]);

  const undoFill = useCallback(() => {
    if (!fillUndo) return;
    replaceText(fillUndo.original);
    setFillUndo(null);
    focusTextarea?.();
  }, [fillUndo, replaceText, focusTextarea]);

  const dismissFillUndo = useCallback(() => setFillUndo(null), []);

  return {
    visible: Boolean(api) && (trimmedLength >= OPTIMIZE_MIN_CHARS || phase === 'loading'),
    active: phase !== 'idle',
    busy: phase === 'loading',
    phase, result, error, errorRetryable, fillUndo, canUndoFill: Boolean(fillUndo),
    canAccept: acceptEnabled,
    toggle, retry: () => void run(), dismiss, accept, fill, undoFill, dismissFillUndo,
  };
}

export function GoalOptimizeButton({ controller, disabled = false }: { controller: GoalOptimizeController; disabled?: boolean }) {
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
      disabled={disabled}
      onClick={controller.toggle}
    >
      {busy ? <span className="goal-optimize-spinner" aria-hidden="true" /> : <span className="goal-optimize-spark" aria-hidden="true">✨</span>}
      <span className="goal-optimize-label">{busy ? t('goalOptimize.busy') : t('goalOptimize.button')}</span>
    </button>
  );
}

function goalOptimizeSourceLabel(result: GoalDraftResult): string {
  if (result.generatedBy === 'rules') {
    if (result.fallbackReason === 'no_agent') return t('goalOptimize.rulesNoAgent');
    if (result.fallbackReason === 'timeout') return t('goalOptimize.rulesTimeout');
    if (result.fallbackReason === 'error') return t('goalOptimize.rulesError');
    return t('goalOptimize.rulesTag');
  }
  const sourceName = result.model?.trim() || result.agent?.trim();
  return sourceName ? t('goalOptimize.aiByTag', sourceName) : t('goalOptimize.aiTag');
}

export function GoalOptimizeStrip({ result, acceptDisabled = false, onAccept, onFill, onDismiss }: {
  result: GoalDraftResult;
  acceptDisabled?: boolean;
  onAccept: () => void;
  onFill: () => void;
  onDismiss: () => void;
}) {
  const sourceLabel = goalOptimizeSourceLabel(result);
  return (
    <div
      className="goal-optimize-strip"
      role="region"
      aria-label={t('goalOptimize.title')}
      data-generated-by={result.generatedBy}
      data-fallback-reason={result.generatedBy === 'rules' && result.fallbackReason ? result.fallbackReason : undefined}
    >
      <div className="goal-optimize-head">
        <span className={`goal-optimize-tag${result.generatedBy === 'rules' ? ' rules' : ''}`} title={sourceLabel}>
          {sourceLabel}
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
        <button type="button" className="goal-optimize-primary" disabled={acceptDisabled} onClick={onAccept}>{t('goalOptimize.accept')}</button>
        <button type="button" className="goal-optimize-secondary" onClick={onFill}>{t('goalOptimize.fill')}</button>
        <button type="button" className="goal-optimize-dismiss" onClick={onDismiss}>{t('goalOptimize.dismiss')}</button>
      </div>
    </div>
  );
}

export function GoalOptimizeNotice({ error, retryable = true, onRetry, onClose }: {
  error: string;
  retryable?: boolean;
  onRetry: () => void;
  onClose: () => void;
}) {
  return (
    <div className="goal-optimize-notice" role="alert">
      <span className="goal-optimize-notice-text">{error}</span>
      {retryable && (
        <button type="button" className="goal-optimize-retry" onClick={onRetry}>{t('goalOptimize.retry')}</button>
      )}
      <button type="button" className="goal-optimize-close" aria-label={t('goalOptimize.close')} title={t('goalOptimize.close')} onClick={onClose}>×</button>
    </div>
  );
}

/** Compact single-line undo affordance shown after fill-to-edit, above the composer. */
export function GoalOptimizeFillUndo({ onUndo, onDismiss }: { onUndo: () => void; onDismiss: () => void }) {
  return (
    <div className="goal-fill-undo" role="status">
      <button type="button" className="goal-fill-undo-action" onClick={onUndo}>{t('goalOptimize.undoFill')}</button>
      <button
        type="button"
        className="goal-fill-undo-close"
        aria-label={t('goalOptimize.close')}
        title={t('goalOptimize.close')}
        onClick={onDismiss}
      >
        ×
      </button>
    </div>
  );
}
