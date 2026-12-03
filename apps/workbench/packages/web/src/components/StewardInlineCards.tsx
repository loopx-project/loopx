import React, { useState } from 'react';
import { t } from '../i18n';
import type {
  Api,
  StewardInlineCard,
  StewardOwnerStep,
  StewardSurfaceSnapshot,
} from '../api';
import type { ManagerMessage } from '../loopx/manager';
import { IconChevron, IconChevronRight } from './icons';

export interface StewardWaitingGoalItem {
  goalId: string;
  title: string;
  summary: string | null;
  threadId: string | null;
}

const BACKGROUND_ROUND_RE =
  /^\s*(?:📋\s*\u7763\u529e|\[(?:background|supervision|steward\.background|continuous_monitor)\]|<persona-supervision-round\s*\/>)/i;

export function isBackgroundStewardMessage(message: ManagerMessage): boolean {
  return BACKGROUND_ROUND_RE.test(message.text);
}

export type StewardMessageGroup =
  | { kind: 'message'; message: ManagerMessage }
  | { kind: 'background_fold'; id: string; messages: ManagerMessage[] };

/**
 * Group consecutive background/supervision messages into muted collapsible folds while
 * keeping every genuine user exchange open and immediately visible.
 */
export function groupStewardMessages(messages: ManagerMessage[]): StewardMessageGroup[] {
  const out: StewardMessageGroup[] = [];
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i]!;
    if (isBackgroundStewardMessage(msg)) {
      const grouped: ManagerMessage[] = [msg];
      // Include the immediate agent follow-up belonging to that background trigger if present.
      if (msg.role === 'user' && i + 1 < messages.length && messages[i + 1]!.role === 'agent') {
        grouped.push(messages[++i]!);
      }
      const prev = out.at(-1);
      if (prev && prev.kind === 'background_fold') {
        prev.messages.push(...grouped);
      } else {
        out.push({ kind: 'background_fold', id: `bg-${msg.id}`, messages: grouped });
      }
    } else {
      out.push({ kind: 'message', message: msg });
    }
  }
  return out;
}

function ownerStepLabel(step: StewardOwnerStep): string {
  switch (step) {
    case 'money':
      return t('loopx.stewardCard.ownerStep.money');
    case 'outward':
      return t('loopx.stewardCard.ownerStep.outward');
    case 'irreversible':
      return t('loopx.stewardCard.ownerStep.irreversible');
  }
}

function cardSummaryTitle(card: StewardInlineCard): string {
  switch (card.kind) {
    case 'followup_due':
      return card.prompt;
    case 'free_text_question':
      return card.question;
    case 'supervision_alert':
      return card.summary;
    default:
      return card.title;
  }
}

export function StewardInlineCards({
  cards,
  api,
  onChanged,
  onOpenThread,
}: {
  cards: StewardInlineCard[];
  api?: Api;
  onChanged: () => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [cardError, setCardError] = useState<Record<string, string>>({});
  const [freeTextMap, setFreeTextMap] = useState<Record<string, string>>({});

  if (!cards.length || !api) return null;

  const runAction = async (cardId: string, fn: () => Promise<unknown>) => {
    setBusyId(cardId);
    setCardError((prev) => {
      const next = { ...prev };
      delete next[cardId];
      return next;
    });
    try {
      await fn();
      onChanged();
    } catch (err) {
      setCardError((prev) => ({
        ...prev,
        [cardId]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      setBusyId((cur) => (cur === cardId ? null : cur));
    }
  };

  return (
    <div className="steward-inline-cards" aria-label={t('loopx.needsYou')}>
      {cards.map((card) => {
        const disabled = busyId === card.id;
        const err = cardError[card.id];
        if (card.kind === 'plan_approval') {
          return (
            <section key={card.id} className="steward-card is-plan" data-card-kind="plan_approval">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.planGate')}</span>
                {card.ownerSteps.map((s) => (
                  <span key={s} className="steward-card-chip">{ownerStepLabel(s)}</span>
                ))}
              </div>
              <div className="steward-card-title">{card.title}</div>
              <ul className="steward-card-list">
                {card.tasks.map((task) => (
                  <li key={task.taskId}>
                    <strong>{task.title}</strong>
                    {task.doneWhen.length > 0 ? ` — ${task.doneWhen.join(' · ')}` : ''}
                  </li>
                ))}
              </ul>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                <button
                  type="button"
                  className="steward-card-btn is-primary"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardApprovePlan(card.planId))}
                >
                  {t('loopx.stewardCard.approve')}
                </button>
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardRejectPlan(card.planId))}
                >
                  {t('loopx.stewardCard.reject')}
                </button>
              </div>
            </section>
          );
        }

        if (card.kind === 'thread_approval') {
          return (
            <section key={card.id} className="steward-card is-approval" data-card-kind="thread_approval">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.approvalGate')}</span>
                <span className="steward-card-source">{card.threadTitle}</span>
              </div>
              <div className="steward-card-title">{card.title}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.options.map((opt) => (
                  <button
                    key={opt.optionId}
                    type="button"
                    className={`steward-card-btn${opt.kind.startsWith('allow') ? ' is-primary' : ''}`}
                    disabled={disabled}
                    onClick={() => void runAction(card.id, () => api.decide(card.approvalId, { optionId: opt.optionId }))}
                  >
                    {opt.name}
                  </button>
                ))}
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'thread_input') {
          const firstQuestion = card.questions[0];
          const singleQuestion = card.questions.length === 1 && firstQuestion;
          const draftKey = `${card.inputId}:${firstQuestion?.id ?? ''}`;
          return (
            <section key={card.id} className="steward-card is-question" data-card-kind="thread_input">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.questionGate')}</span>
                <span className="steward-card-source">{card.threadTitle}</span>
              </div>
              <div className="steward-card-title">{firstQuestion?.question ?? card.title}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {singleQuestion && firstQuestion.options.map((opt) => (
                  <button
                    key={opt.value}
                    type="button"
                    className="steward-card-btn"
                    disabled={disabled}
                    onClick={() =>
                      void runAction(card.id, () =>
                        api.answerInput(card.inputId, { answers: { [firstQuestion.id]: [opt.value] } }),
                      )
                    }
                  >
                    {opt.label}
                  </button>
                ))}
                {singleQuestion && firstQuestion.freeText && (
                  <form
                    className="steward-card-inline-reply"
                    onSubmit={(ev) => {
                      ev.preventDefault();
                      const val = (freeTextMap[draftKey] ?? '').trim();
                      if (!val) return;
                      void runAction(card.id, async () => {
                        await api.answerInput(card.inputId, { answers: { [firstQuestion.id]: [val] } });
                        setFreeTextMap((prev) => ({ ...prev, [draftKey]: '' }));
                      });
                    }}
                  >
                    <input
                      type="text"
                      value={freeTextMap[draftKey] ?? ''}
                      onChange={(ev) => setFreeTextMap((prev) => ({ ...prev, [draftKey]: ev.target.value }))}
                      placeholder={t('loopx.stewardAskInput')}
                      disabled={disabled}
                    />
                    <button type="submit" className="steward-card-btn is-primary" disabled={disabled}>
                      {t('loopx.stewardCard.approve')}
                    </button>
                  </form>
                )}
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'concern_report') {
          return (
            <section key={card.id} className="steward-card is-receipt" data-card-kind="concern_report">
              <div className="steward-card-head">
                <span className="steward-card-badge is-ok">{t('loopx.stewardCard.concernReceipt')}</span>
              </div>
              <div className="steward-card-title">{card.title}</div>
              <p className="steward-card-body">{card.reportText}</p>
              {card.reportEvidence && <p className="steward-card-meta">{card.reportEvidence}</p>}
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                <button
                  type="button"
                  className="steward-card-btn is-primary"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardAckConcern(card.concernId))}
                >
                  {t('loopx.stewardCard.ack')}
                </button>
                {card.targetThreadId && onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.targetThreadId!)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'followup_due') {
          return (
            <section key={card.id} className="steward-card is-followup" data-card-kind="followup_due">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.followupDue')}</span>
              </div>
              <div className="steward-card-title">{card.prompt}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                <button
                  type="button"
                  className="steward-card-btn is-primary"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardAckFollowup(card.followupId, card.dueAt))}
                >
                  {t('loopx.stewardCard.ack')}
                </button>
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardCancelFollowup(card.followupId))}
                >
                  {t('loopx.stewardCard.cancel')}
                </button>
              </div>
            </section>
          );
        }

        if (card.kind === 'free_text_question') {
          const draftKey = `ftq:${card.threadId}`;
          return (
            <section key={card.id} className="steward-card is-question" data-card-kind="free_text_question">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">{t('loopx.stewardCard.verifiedQuestion')}</span>
                <span className="steward-card-source">{card.threadTitle}</span>
              </div>
              <div className="steward-card-title">{card.question}</div>
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.options.map((opt) => (
                  <button
                    key={opt}
                    type="button"
                    className="steward-card-btn"
                    disabled={disabled}
                    onClick={() => void runAction(card.id, () => api.stewardAnswerFreeTextQuestion(card.threadId, opt))}
                  >
                    {opt}
                  </button>
                ))}
                <form
                  className="steward-card-inline-reply"
                  onSubmit={(ev) => {
                    ev.preventDefault();
                    const val = (freeTextMap[draftKey] ?? '').trim();
                    if (!val) return;
                    void runAction(card.id, async () => {
                      await api.stewardAnswerFreeTextQuestion(card.threadId, val);
                      setFreeTextMap((prev) => ({ ...prev, [draftKey]: '' }));
                    });
                  }}
                >
                  <input
                    type="text"
                    value={freeTextMap[draftKey] ?? ''}
                    onChange={(ev) => setFreeTextMap((prev) => ({ ...prev, [draftKey]: ev.target.value }))}
                    placeholder={t('loopx.stewardAskInput')}
                    disabled={disabled}
                  />
                  <button type="submit" className="steward-card-btn is-primary" disabled={disabled}>
                    {t('loopx.stewardCard.reply')}
                  </button>
                </form>
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardDismissFreeTextQuestion(card.threadId))}
                >
                  {t('loopx.stewardCard.dismiss')}
                </button>
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        if (card.kind === 'supervision_alert') {
          return (
            <section key={card.id} className="steward-card is-plan" data-card-kind="supervision_alert">
              <div className="steward-card-head">
                <span className="steward-card-badge is-warn">
                  {card.alertKind === 'no_progress'
                    ? t('loopx.stewardCard.noProgress')
                    : t('loopx.stewardCard.supervisionAlert')}
                </span>
                <span className="steward-card-source">{card.threadTitle}</span>
              </div>
              <div className="steward-card-title">{card.summary}</div>
              {card.detail && <p className="steward-card-meta">{card.detail}</p>}
              {err && <p className="steward-card-err" role="alert">{err}</p>}
              <div className="steward-card-actions">
                {card.alertKind === 'no_progress' && (
                  <button
                    type="button"
                    className="steward-card-btn is-primary"
                    disabled={disabled}
                    onClick={() =>
                      void runAction(card.id, async () => {
                        await api.stewardInterruptAgent(card.threadId);
                        await api.stewardDismissAlert(card.threadId);
                      })
                    }
                  >
                    {t('loopx.stewardCard.stop')}
                  </button>
                )}
                <button
                  type="button"
                  className="steward-card-btn"
                  disabled={disabled}
                  onClick={() => void runAction(card.id, () => api.stewardDismissAlert(card.threadId))}
                >
                  {t('loopx.stewardCard.dismiss')}
                </button>
                {onOpenThread && (
                  <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId)}>
                    {t('loopx.stewardCard.openSession')}
                  </button>
                )}
              </div>
            </section>
          );
        }

        return (
          <section key={card.id} className="steward-card is-plan" data-card-kind="review_escalated">
            <div className="steward-card-head">
              <span className="steward-card-badge is-warn">{t('loopx.stewardCard.reviewEscalated')}</span>
              <span className="steward-card-chip">
                {card.reworkCount}/{card.maxReworkRounds}
              </span>
            </div>
            <div className="steward-card-title">{card.title}</div>
            <p className="steward-card-body">{card.summary}</p>
            {card.findings.length > 0 && (
              <ul className="steward-card-list">
                {card.findings.map((f, idx) => (
                  <li key={`${card.taskId}-f-${idx}`}>
                    <strong>{f.criterion}</strong> — {f.detail}
                  </li>
                ))}
              </ul>
            )}
            {err && <p className="steward-card-err" role="alert">{err}</p>}
            <div className="steward-card-actions">
              <button
                type="button"
                className="steward-card-btn is-primary"
                disabled={disabled}
                onClick={() => void runAction(card.id, () => api.stewardReviewTask(card.taskId, { action: 'accept' }))}
              >
                {t('loopx.stewardCard.acceptReview')}
              </button>
              <button
                type="button"
                className="steward-card-btn"
                disabled={disabled}
                onClick={() => void runAction(card.id, () => api.stewardReviewTask(card.taskId, { action: 'rework' }))}
              >
                {t('loopx.stewardCard.reworkAgain')}
              </button>
              {card.threadId && onOpenThread && (
                <button type="button" className="steward-card-link" onClick={() => onOpenThread(card.threadId!)}>
                  {t('loopx.stewardCard.openSession')}
                </button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

type DockTab = 'needs_you' | 'in_progress' | 'reviewing' | 'concerns' | null;

export function StewardStatusDock({
  waitingGoals,
  surface,
  api,
  onChanged,
  onOpenGoal,
  onOpenThread,
  onOpenGoalsOverview,
}: {
  waitingGoals: StewardWaitingGoalItem[];
  surface: StewardSurfaceSnapshot | null;
  api?: Api;
  onChanged: () => void;
  onOpenGoal?: (goalId: string) => void;
  onOpenThread?: (threadId: string) => void;
  onOpenGoalsOverview?: () => void;
}) {
  const [openTab, setOpenTab] = useState<DockTab>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [trayError, setTrayError] = useState<Record<string, string>>({});
  const needsYouCount = waitingGoals.length + (surface?.counts.needsYou ?? 0);
  const inProgressItems = surface?.inProgress ?? [];
  const reviewingItems = surface?.stewardReviewing ?? [];
  const concernCount = (surface?.counts.openConcerns ?? 0) + (surface?.followups.length ?? 0);
  const globalSupervisionOn = surface?.supervisionEnabled === true;

  const runTrayAction = async (itemId: string, fn: () => Promise<unknown>) => {
    setBusyKey(itemId);
    setTrayError((prev) => {
      const next = { ...prev };
      delete next[itemId];
      return next;
    });
    try {
      await fn();
      onChanged();
    } catch (err) {
      setTrayError((prev) => ({
        ...prev,
        [itemId]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      setBusyKey((cur) => (cur === itemId ? null : cur));
    }
  };

  const renderTaskSupervisionControls = (item: StewardSurfaceSnapshot['inProgress'][number]) => {
    if (!item.taskId || !api) return null;
    const grant = item.supervisionGrant ?? null;
    const activeGrant = grant && grant.revokedAt === null ? grant : null;
    const isBusy = busyKey === item.id;
    const err = trayError[item.id];
    const scopeText = activeGrant
      ? t('loopx.stewardSupervision.granted', activeGrant.actions.join(', '), activeGrant.scopeCwd)
      : grant?.revokedAt
        ? t('loopx.stewardSupervision.revoked', item.cwd)
        : t('loopx.stewardSupervision.notGranted', item.cwd);
    return (
      <div className="steward-tray-supervision" data-task-supervision={item.taskId}>
        <span className="steward-tray-sub">
          {scopeText}
          {!globalSupervisionOn ? ` · ${t('loopx.stewardSupervision.globalOff')}` : ''}
        </span>
        {activeGrant && api.stewardRevokeTaskSupervision && (
          <button
            type="button"
            className="steward-tray-stop"
            data-supervision-action="revoke"
            disabled={isBusy}
            onClick={() => void runTrayAction(item.id, () => api.stewardRevokeTaskSupervision(item.taskId!))}
          >
            {t('loopx.stewardSupervision.revoke')}
          </button>
        )}
        {!activeGrant && api.stewardGrantTaskSupervision && (
          <button
            type="button"
            className="steward-tray-stop"
            data-supervision-action="grant"
            disabled={isBusy}
            onClick={() =>
              void runTrayAction(item.id, () =>
                api.stewardGrantTaskSupervision(item.taskId!, {
                  actions: ['retry', 'review', 'rework'],
                  scopeCwd: item.cwd,
                }),
              )
            }
          >
            {t('loopx.stewardSupervision.grant')}
          </button>
        )}
        {err && <p className="steward-card-err" role="alert">{err}</p>}
      </div>
    );
  };

  if (needsYouCount === 0 && inProgressItems.length === 0 && reviewingItems.length === 0 && concernCount === 0) {
    return null;
  }

  const toggle = (tab: Exclude<DockTab, null>) => {
    setOpenTab((cur) => (cur === tab ? null : tab));
  };

  return (
    <div className="steward-asks" aria-label={t('loopx.needsYou')}>
      {openTab === 'needs_you' && needsYouCount > 0 && (
        <section className="steward-tray">
          <ul className="steward-tray-list">
            {waitingGoals.slice(0, 5).map((item) => (
              <li key={item.goalId} className="steward-tray-item">
                <button
                  type="button"
                  className="steward-tray-row"
                  onClick={() => {
                    setOpenTab(null);
                    if (item.threadId && onOpenThread) onOpenThread(item.threadId);
                    else onOpenGoal?.(item.goalId);
                  }}
                >
                  <span className="steward-tray-title">{item.title}</span>
                  {item.summary && <span className="steward-tray-sub">{item.summary}</span>}
                </button>
              </li>
            ))}
            {(surface?.inlineCards ?? []).slice(0, 5).map((card) => (
              <li key={card.id} className="steward-tray-item">
                <div className="steward-tray-row is-static">
                  <span className="steward-tray-title">
                    {cardSummaryTitle(card)}
                  </span>
                  <span className="steward-tray-sub">{card.kind}</span>
                </div>
              </li>
            ))}
            {waitingGoals.length > 5 && onOpenGoalsOverview && (
              <li className="steward-tray-item">
                <button type="button" className="steward-tray-more" onClick={() => { setOpenTab(null); onOpenGoalsOverview(); }}>
                  <span>{t('overview.viewAll')}</span>
                  <IconChevronRight size={12} />
                </button>
              </li>
            )}
          </ul>
        </section>
      )}

      {openTab === 'in_progress' && inProgressItems.length > 0 && (
        <section className="steward-tray">
          <ul className="steward-tray-list">
            {inProgressItems.map((item) => (
              <li key={item.id} className="steward-tray-item steward-tray-with-action">
                <button
                  type="button"
                  className="steward-tray-row"
                  onClick={() => {
                    setOpenTab(null);
                    if (item.threadId) onOpenThread?.(item.threadId);
                  }}
                >
                  <span className="steward-tray-title">{item.title}</span>
                  {item.summary && <span className="steward-tray-sub">{item.summary}</span>}
                </button>
                {renderTaskSupervisionControls(item)}
                {item.threadId && api?.stewardInterruptAgent && (
                  <button
                    type="button"
                    className="steward-tray-stop"
                    disabled={busyKey === item.id}
                    onClick={() => void runTrayAction(item.id, () => api.stewardInterruptAgent(item.threadId!))}
                  >
                    {t('loopx.stewardCard.stop')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {openTab === 'reviewing' && reviewingItems.length > 0 && (
        <section className="steward-tray">
          <ul className="steward-tray-list">
            {reviewingItems.map((item) => (
              <li key={item.id} className="steward-tray-item steward-tray-with-action">
                <button
                  type="button"
                  className="steward-tray-row"
                  onClick={() => {
                    setOpenTab(null);
                    if (item.threadId) onOpenThread?.(item.threadId);
                  }}
                >
                  <span className="steward-tray-title">{item.title}</span>
                  {item.summary && <span className="steward-tray-sub">{item.summary}</span>}
                </button>
                {renderTaskSupervisionControls(item)}
                {item.taskId && api?.stewardReviewTask && (
                  <button
                    type="button"
                    className="steward-tray-stop"
                    disabled={busyKey === item.id}
                    onClick={() => void runTrayAction(item.id, () => api.stewardReviewTask(item.taskId!))}
                  >
                    {t('loopx.stewardCard.reviewNow')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      {openTab === 'concerns' && concernCount > 0 && (
        <section className="steward-tray">
          <ul className="steward-tray-list">
            {(surface?.concerns ?? []).map((c) => (
              <li key={c.id} className="steward-tray-item steward-tray-with-action">
                <div className="steward-tray-row is-static">
                  <span className="steward-tray-title">{c.title}</span>
                  <span className="steward-tray-sub">{c.reportText || c.conditionSummary}</span>
                </div>
                {api?.stewardCancelConcern && c.status === 'open' && (
                  <button
                    type="button"
                    className="steward-tray-stop"
                    onClick={() => void api.stewardCancelConcern(c.id).then(onChanged)}
                  >
                    {t('loopx.stewardCard.cancel')}
                  </button>
                )}
              </li>
            ))}
            {(surface?.followups ?? []).map((f) => (
              <li key={f.id} className="steward-tray-item steward-tray-with-action">
                <div className="steward-tray-row is-static">
                  <span className="steward-tray-title">{f.prompt}</span>
                  <span className="steward-tray-sub">{f.status === 'due' ? t('loopx.stewardCard.followupDue') : f.dueAt}</span>
                </div>
                {api?.stewardCancelFollowup && (
                  <button
                    type="button"
                    className="steward-tray-stop"
                    onClick={() => void api.stewardCancelFollowup(f.id).then(onChanged)}
                  >
                    {t('loopx.stewardCard.cancel')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="steward-ask-orb-row">
        {needsYouCount > 0 && (
          <button type="button" className="steward-ask-orb" data-dock-pill="needs_you" aria-expanded={openTab === 'needs_you'} onClick={() => toggle('needs_you')}>
            <span className="steward-ask-dot" aria-hidden="true" />
            <span>{t('loopx.needsYouCount', needsYouCount)}</span>
            <IconChevron size={13} open={openTab === 'needs_you'} />
          </button>
        )}
        {inProgressItems.length > 0 && (
          <button type="button" className="steward-ask-orb is-working" data-dock-pill="in_progress" aria-expanded={openTab === 'in_progress'} onClick={() => toggle('in_progress')}>
            <span className="steward-dock-dot is-working" aria-hidden="true" />
            <span>{t('loopx.stewardDock.inProgress', inProgressItems.length)}</span>
            <IconChevron size={13} open={openTab === 'in_progress'} />
          </button>
        )}
        {reviewingItems.length > 0 && (
          <button type="button" className="steward-ask-orb is-neutral" data-dock-pill="reviewing" aria-expanded={openTab === 'reviewing'} onClick={() => toggle('reviewing')}>
            <span className="steward-dock-dot is-neutral" aria-hidden="true" />
            <span>{t('loopx.stewardDock.reviewing', reviewingItems.length)}</span>
            <IconChevron size={13} open={openTab === 'reviewing'} />
          </button>
        )}
        {concernCount > 0 && (
          <button type="button" className="steward-ask-orb is-neutral" data-dock-pill="concerns" aria-expanded={openTab === 'concerns'} onClick={() => toggle('concerns')}>
            <span>{t('loopx.stewardDock.concerns', concernCount)}</span>
            <IconChevron size={13} open={openTab === 'concerns'} />
          </button>
        )}
      </div>
    </div>
  );
}
