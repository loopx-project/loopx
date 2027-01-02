import { useEffect, useMemo, useRef, useState } from 'react';
import type { InsightDeckItem, InsightDecisionOption } from '../../../daemon/src/a2ui-briefing';
import { safeSurfaceUrl } from '../a2ui/goal-surface';
import { t } from '../i18n';
import type { LoopxGoalDetail, LoopxTodoItem } from '../loopx/goal-detail';
import { goalDisplayTitle } from '../loopx/goal-summary';
import {
  defaultTodoActorAgent,
  executeTodoMutationOneClick,
  fetchGoalTasks,
  isTaskDone,
  isUserGateTask,
  knownAgents,
  nextMorningResumeWhen,
  TodoApiError,
  type GateDecisionOutcome,
} from '../loopx/tasks';
import { GoalArtifact } from './GoalItemActions';
import { IconAlertTriangle, IconArrowLeft, IconCheck, IconExternal, IconSideChat } from './icons';

type CoreNativeChoice = 'approve' | 'reject' | 'cancel' | 'complete' | 'defer';

export function openUserTodosOf(detail?: LoopxGoalDetail): LoopxTodoItem[] {
  return (detail?.userTodos.items ?? []).filter(item => !isTaskDone(item.status));
}

/** Match a declarative InsightDeck todoId against canonical Core user todos (accepting checklist's `todo-` prefix). */
export function findMatchingUserTodo(
  items: readonly LoopxTodoItem[] | undefined,
  todoId?: string,
): LoopxTodoItem | null {
  const trimmed = todoId?.trim();
  if (!trimmed || !items?.length) return null;
  const exact = items.find(row => row.id === trimmed);
  if (exact) return exact;
  if (trimmed.startsWith('todo-')) {
    const stripped = trimmed.slice(5);
    if (stripped) return items.find(row => row.id === stripped) ?? null;
  }
  return null;
}

export function canOpenDecisionPage(item: InsightDeckItem, detail?: LoopxGoalDetail): boolean {
  if (item.kind !== 'decision') return false;
  if (item.options && item.options.length > 0) return true;
  if (item.todoId) return Boolean(findMatchingUserTodo(openUserTodosOf(detail), item.todoId));
  return false;
}

function initialOptionId(options?: readonly InsightDecisionOption[]): string | null {
  if (!options?.length) return null;
  if (options.length === 1) return options[0].id;
  const recommended = options.filter(opt => opt.recommended);
  return recommended.length === 1 ? recommended[0].id : null;
}

function formatOptionChoiceNote(option: InsightDecisionOption, extraNote: string): string {
  const base = `Selected option ${option.id}: ${option.label}`;
  const trimmed = extraNote.trim();
  return trimmed ? `${base} — ${trimmed}` : base;
}

function formatOptionDiscussDraft(item: InsightDeckItem, option: InsightDecisionOption, extraNote: string): string {
  const lines = [
    t('a2ui.decision.discussSelection', item.title, option.label),
    option.summary ? `${option.id}: ${option.summary}` : null,
    extraNote.trim() || null,
  ].filter(Boolean);
  return lines.join('\n');
}

export function GoalDecisionPage({
  item,
  goalId,
  hostId,
  token,
  detail,
  writable,
  onBack,
  onDiscuss,
  onOpenFile,
  onResolved,
}: {
  item: InsightDeckItem;
  goalId: string;
  hostId?: string | null;
  token?: string;
  detail?: LoopxGoalDetail;
  writable: boolean;
  onBack: () => void;
  onDiscuss?: (prompt: string) => void;
  onOpenFile?: (path: string) => Promise<void>;
  onResolved: (message: string) => void;
}) {
  const openTodos = useMemo(() => openUserTodosOf(detail), [detail]);
  const hasExplicitTodoId = Boolean(item.todoId?.trim());
  const explicitTodo = useMemo(
    () => (hasExplicitTodoId ? findMatchingUserTodo(openTodos, item.todoId) : null),
    [hasExplicitTodoId, item.todoId, openTodos],
  );
  const [pickedTodoId, setPickedTodoId] = useState<string | null>(null);
  const activeTodo = useMemo(
    () => (hasExplicitTodoId
      ? explicitTodo
      : (pickedTodoId ? openTodos.find(row => row.id === pickedTodoId) ?? null : null)),
    [hasExplicitTodoId, explicitTodo, pickedTodoId, openTodos],
  );

  const options = item.options ?? [];
  const hasOptions = options.length > 0;
  const [selectedOptionId, setSelectedOptionId] = useState<string | null>(() => initialOptionId(item.options));
  const selectedOption = useMemo(
    () => options.find(opt => opt.id === selectedOptionId) ?? null,
    [options, selectedOptionId],
  );

  const isGate = activeTodo ? isUserGateTask(activeTodo.taskClass) : false;
  const [nativeChoice, setNativeChoice] = useState<CoreNativeChoice | null>(
    () => (hasOptions && isGate ? null : isGate ? 'approve' : 'complete'),
  );
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const prevActiveTodoIdRef = useRef<string | null>(activeTodo?.id ?? null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const nextId = activeTodo?.id ?? null;
    if (!nextId) return;
    const prevId = prevActiveTodoIdRef.current;
    prevActiveTodoIdRef.current = nextId;
    if (prevId !== null && prevId !== nextId) {
      setNativeChoice(hasOptions && isGate ? null : isGate ? 'approve' : 'complete');
      return;
    }
    setNativeChoice(current => {
      if (hasOptions && isGate) {
        return current === 'approve' || current === 'reject' || current === 'cancel' ? current : null;
      }
      const validForKind = isGate
        ? current === 'approve' || current === 'reject' || current === 'cancel'
        : current === 'complete' || current === 'defer';
      return validForKind ? current : (isGate ? 'approve' : 'complete');
    });
  }, [activeTodo?.id, isGate, hasOptions]);

  const canWriteCore = writable && Boolean(activeTodo);

  async function resolveActorAgent(todo: LoopxTodoItem, signal: AbortSignal): Promise<string> {
    try {
      const snapshot = await fetchGoalTasks(token, goalId, signal, hostId);
      const live = snapshot.user.tasks.find(row => row.id === todo.id);
      return defaultTodoActorAgent(
        {
          role: 'user',
          taskClass: live?.taskClass ?? todo.taskClass,
          boundAgent: live?.boundAgent ?? null,
          blocksAgent: live?.blocksAgent ?? null,
        },
        knownAgents(snapshot),
        snapshot.registeredAgents !== undefined,
      );
    } catch {
      return '';
    }
  }

  async function submitCoreTodo(
    todo: LoopxTodoItem,
    action: { kind: 'resolve' | 'complete' | 'defer'; decision?: GateDecisionOutcome; noteText?: string; summary: string },
    successMessage: string,
  ) {
    if (busy || !writable) return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    setError(null);
    try {
      const agentId = await resolveActorAgent(todo, controller.signal);
      if (!mountedRef.current || controller.signal.aborted) return;
      const result = await executeTodoMutationOneClick(token, {
        goalId,
        todoId: todo.id,
        role: 'user',
        taskClass: todo.taskClass,
        kind: action.kind,
        ...(action.decision ? { decision: action.decision } : {}),
        ...(action.kind === 'defer' ? { resumeWhen: nextMorningResumeWhen() } : {}),
        ...(agentId ? { agentId } : {}),
        ...(action.noteText ? { note: action.noteText } : {}),
        summary: action.summary,
      }, controller.signal, hostId);
      if (!mountedRef.current || controller.signal.aborted) return;
      if (result.stale) {
        setError(t('a2ui.decision.stale'));
        return;
      }
      if (result.error || result.status === 'failed' || result.status === 'gated') {
        setError(result.error ?? result.gate?.summary ?? t('a2ui.decision.failed'));
        return;
      }
      onResolved(successMessage);
    } catch (cause) {
      if (!mountedRef.current) return;
      if (cause instanceof DOMException && cause.name === 'AbortError') return;
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return;
      if (cause instanceof TodoApiError) {
        setError(cause.gate?.summary ? `${cause.message} — ${cause.gate.summary}` : cause.message);
      } else {
        setError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('a2ui.decision.failed'));
      }
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
      if (mountedRef.current) setBusy(false);
    }
  }

  function handlePrimarySubmit() {
    if (hasOptions) {
      if (!selectedOption) return;
      if (canWriteCore && activeTodo) {
        const noteText = formatOptionChoiceNote(selectedOption, note);
        if (isGate) {
          if (nativeChoice !== 'approve' && nativeChoice !== 'reject' && nativeChoice !== 'cancel') return;
          void submitCoreTodo(
            activeTodo,
            {
              kind: 'resolve',
              decision: nativeChoice,
              noteText,
              summary: `${nativeChoice} ${activeTodo.id} (${selectedOption.id})`,
            },
            t(`a2ui.decision.recorded.${nativeChoice}`),
          );
          return;
        }
        void submitCoreTodo(
          activeTodo,
          {
            kind: 'complete',
            noteText,
            summary: `Select ${selectedOption.id} for ${activeTodo.id}`,
          },
          t('a2ui.decision.recordedOption', selectedOption.label),
        );
        return;
      }
      if (onDiscuss) {
        onDiscuss(formatOptionDiscussDraft(item, selectedOption, note));
        onBack();
      }
      return;
    }

    if (canWriteCore && activeTodo && nativeChoice) {
      const trimmedNote = note.trim() || undefined;
      if (nativeChoice === 'approve' || nativeChoice === 'reject' || nativeChoice === 'cancel') {
        void submitCoreTodo(
          activeTodo,
          {
            kind: 'resolve',
            decision: nativeChoice,
            noteText: trimmedNote,
            summary: `${nativeChoice} ${activeTodo.id}`,
          },
          t(`a2ui.decision.recorded.${nativeChoice}`),
        );
      } else if (nativeChoice === 'defer') {
        void submitCoreTodo(
          activeTodo,
          { kind: 'defer', noteText: trimmedNote, summary: `defer ${activeTodo.id}` },
          t('a2ui.decision.recorded.defer'),
        );
      } else {
        void submitCoreTodo(
          activeTodo,
          { kind: 'complete', noteText: trimmedNote, summary: `complete ${activeTodo.id}` },
          t('a2ui.decision.recorded.complete'),
        );
      }
    }
  }

  const nativeChoices: Array<{ id: CoreNativeChoice; label: string; summary: string }> = isGate
    ? [
      { id: 'approve', label: t('loopx.tasks.action.approve'), summary: t('a2ui.decision.gateApproveHint') },
      { id: 'reject', label: t('loopx.tasks.action.reject'), summary: t('a2ui.decision.gateRejectHint') },
      { id: 'cancel', label: t('loopx.tasks.action.cancel'), summary: t('a2ui.decision.gateCancelHint') },
    ]
    : [
      { id: 'complete', label: t('loopx.tasks.action.complete'), summary: t('a2ui.decision.actionCompleteHint') },
      { id: 'defer', label: t('loopx.tasks.action.defer'), summary: t('a2ui.decision.actionDeferHint') },
    ];

  const gateChoiceReady = !isGate || nativeChoice === 'approve' || nativeChoice === 'reject' || nativeChoice === 'cancel';
  const primaryDisabled = busy || (hasOptions
    ? (!selectedOption || (canWriteCore ? !gateChoiceReady : !onDiscuss))
    : (!canWriteCore || !nativeChoice));
  const fallbackChoice: CoreNativeChoice = nativeChoice ?? (isGate ? 'approve' : 'complete');
  const primaryLabel = busy
    ? t('a2ui.action.working')
    : hasOptions
      ? canWriteCore
        ? (!selectedOption
          ? t('a2ui.decision.chooseOne')
          : isGate
            ? (!gateChoiceReady ? t('a2ui.decision.actionLabel') : t(`a2ui.decision.confirm.${fallbackChoice}`))
            : t('a2ui.decision.confirmOption', selectedOption.label))
        : (selectedOption ? t('a2ui.decision.sendOptionToChat', selectedOption.label) : t('a2ui.decision.chooseOne'))
      : t(`a2ui.decision.confirm.${fallbackChoice}`);

  return (
    <section className="gs-card gs-decision-page" data-testid="gs-decision-page" aria-label={item.title}>
      <header className="gs-decision-head">
        <button type="button" className="gs-decision-back" data-testid="gs-decision-back" disabled={busy} onClick={onBack}>
          <IconArrowLeft size={15} />
          <span>{t('a2ui.decision.back')}</span>
        </button>
        <span className="gs-chip">{activeTodo ? t('a2ui.decision.coreBound') : t('a2ui.brief.decision')}</span>
      </header>

      <div className="gs-decision-intro">
        <h2 className="gs-decision-title">{item.title}</h2>
        {item.detail && <p className="gs-row-detail">{item.detail}</p>}
      </div>

      {hasOptions && (
        <div className="gs-decision-section">
          <p className="gs-label">{t('a2ui.decision.optionsLabel')}</p>
          <div className="gs-solutions">
            {options.map(option => {
              const selected = option.id === selectedOptionId;
              const previewUrl = safeSurfaceUrl(option.previewUrl);
              return (
                <article
                  key={option.id}
                  className="gs-solution gs-decision-option"
                  data-selected={selected || undefined}
                  data-testid={`gs-decision-option-${option.id}`}
                >
                  <button
                    type="button"
                    className="gs-decision-option-btn"
                    aria-pressed={selected}
                    disabled={busy}
                    onClick={() => setSelectedOptionId(option.id)}
                  >
                    <div className="gs-row-head">
                      <span className="gs-decision-radio" aria-hidden="true">
                        {selected && <IconCheck size={11} />}
                      </span>
                      <span className="gs-row-title">{option.label}</span>
                      {option.recommended && <span className="gs-chip">{t('a2ui.solution.recommended')}</span>}
                    </div>
                    {option.summary && <p className="gs-row-detail">{option.summary}</p>}
                    {option.tradeoffs && option.tradeoffs.length > 0 && (
                      <ul className="gs-tradeoffs">
                        {option.tradeoffs.map((line, idx) => <li key={idx}>{line}</li>)}
                      </ul>
                    )}
                  </button>
                  {previewUrl && !previewUrl.startsWith('/') && (
                    <a className="gs-link" href={previewUrl} target="_blank" rel="noopener noreferrer">
                      {t('a2ui.solution.preview')}<IconExternal size={12} />
                    </a>
                  )}
                </article>
              );
            })}
          </div>
        </div>
      )}

      {!hasExplicitTodoId && writable && openTodos.length >= 1 && (
        <div className="gs-decision-section" data-testid="gs-decision-todo-picker">
          <p className="gs-label">{t('a2ui.decision.linkCoreTodo')}</p>
          <ul className="gs-decision-todo-list">
            <li>
              <button
                type="button"
                className="gs-decision-todo-row"
                aria-pressed={activeTodo === null}
                disabled={busy}
                data-testid="gs-decision-pick-todo-none"
                onClick={() => setPickedTodoId(null)}
              >
                <span className="gs-decision-radio" aria-hidden="true">
                  {activeTodo === null && <IconCheck size={11} />}
                </span>
                <span className="gs-decision-todo-text">{t('a2ui.decision.noCoreTodo')}</span>
              </button>
            </li>
            {openTodos.map(todo => {
              const picked = todo.id === activeTodo?.id;
              return (
                <li key={todo.id}>
                  <button
                    type="button"
                    className="gs-decision-todo-row"
                    aria-pressed={picked}
                    disabled={busy}
                    data-testid={`gs-decision-pick-todo-${todo.id}`}
                    onClick={() => setPickedTodoId(prev => (prev === todo.id ? null : todo.id))}
                  >
                    <span className="gs-decision-radio" aria-hidden="true">
                      {picked && <IconCheck size={11} />}
                    </span>
                    <span className="gs-decision-todo-text">{goalDisplayTitle(todo.text)}</span>
                    {todo.priority && <span className="gs-count">{todo.priority}</span>}
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {activeTodo && (
        <div className="gs-decision-core" data-testid="gs-decision-core-context">
          <div className="gs-row-head">
            <span className="gs-count">{t('a2ui.decision.coreTodoLabel')}</span>
            {activeTodo.priority && <span className="gs-count">{activeTodo.priority}</span>}
          </div>
          <p className="gs-row-title">{goalDisplayTitle(activeTodo.text)}</p>
          {activeTodo.note && <p className="gs-meta">{activeTodo.note}</p>}
          {activeTodo.reviewMaterials && activeTodo.reviewMaterials.length > 0 && (
            <div className="gs-decision-materials">
              {activeTodo.reviewMaterials.map((mat, idx) => (
                <GoalArtifact key={idx} item={mat} onOpenFile={onOpenFile} />
              ))}
            </div>
          )}
        </div>
      )}

      {activeTodo && writable && (!hasOptions || isGate) && (
        <div className="gs-decision-section">
          <p className="gs-label">{t('a2ui.decision.actionLabel')}</p>
          <div className="gs-solutions">
            {nativeChoices.map(choice => {
              const selected = choice.id === nativeChoice;
              return (
                <article
                  key={choice.id}
                  className="gs-solution gs-decision-option"
                  data-selected={selected || undefined}
                  data-testid={`gs-decision-native-${choice.id}`}
                >
                  <button
                    type="button"
                    className="gs-decision-option-btn"
                    aria-pressed={selected}
                    disabled={busy}
                    onClick={() => setNativeChoice(choice.id)}
                  >
                    <div className="gs-row-head">
                      <span className="gs-decision-radio" aria-hidden="true">
                        {selected && <IconCheck size={11} />}
                      </span>
                      <span className="gs-row-title">{choice.label}</span>
                    </div>
                    <p className="gs-row-detail">{choice.summary}</p>
                  </button>
                </article>
              );
            })}
          </div>
        </div>
      )}

      <label className="gs-decision-note">
        <span>{t('a2ui.decision.noteLabel')}</span>
        <input
          type="text"
          value={note}
          disabled={busy}
          placeholder={t('a2ui.decision.notePlaceholder')}
          onChange={event => setNote(event.target.value)}
        />
      </label>

      {error && (
        <p className="gs-outcome" role="alert" data-testid="gs-decision-error">
          <IconAlertTriangle size={14} />
          <span>{error}</span>
        </p>
      )}

      <footer className="gs-decision-foot">
        {onDiscuss && (
          <button
            type="button"
            className="ghost"
            disabled={busy}
            data-testid="gs-decision-discuss-btn"
            onClick={() => {
              onDiscuss(item.actionPrompt ?? item.title);
              onBack();
            }}
          >
            <IconSideChat size={14} />
            <span>{t('a2ui.decision.goChat')}</span>
          </button>
        )}
        {(hasOptions || canWriteCore) && (
          <button
            type="button"
            className="primary"
            data-testid="gs-decision-submit"
            disabled={primaryDisabled}
            aria-busy={busy}
            onClick={handlePrimarySubmit}
          >
            {primaryLabel}
          </button>
        )}
      </footer>
    </section>
  );
}
