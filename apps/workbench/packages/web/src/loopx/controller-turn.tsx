import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Dialog } from '../components/Dialog';
import type { DraftSendIdentity } from '../drafts';
import { t } from '../i18n';
import { ActionError, applyLifecycle, previewLifecycle, type LifecycleProposal } from './actions';
import { fetchControllerTurn, LoopxError, submitControllerText, type ControllerTurn } from './launch';

interface Readback {
  scope: string;
  token?: string;
  turn: ControllerTurn | null;
  unavailable: boolean;
}

export interface ControllerSuppressionState {
  discovering: boolean;
  turn: ControllerTurn | null;
  unavailable: boolean;
}

/**
 * Ordinary Hub approvals/plans and main-conversation Steward supervision surfaces
 * cannot run against a C1 Controller turn or while its discovery/recovery is pending;
 * rendering ActionSheet hides ControllerTurnNotice/composer and rendering LoopSupervisionBar
 * exposes dead MainConversationDock controls.
 */
export function suppressOrdinaryActionSheet(controller: ControllerSuppressionState): boolean {
  return Boolean(controller.discovering || controller.turn || controller.unavailable);
}

/**
 * Gate main-conversation Goal binding and Steward matter polling on the same C1 suppression
 * predicate so attached, discovering, or unavailable Controller sessions never poll
 * Steward state or render LoopSupervisionBar / MainConversationDock / LoopInlineTaskCards.
 */
export function resolveMainConversationGoalId(
  controller: ControllerSuppressionState,
  candidateGoalId: string | null,
): string | null {
  return suppressOrdinaryActionSheet(controller) ? null : candidateGoalId;
}

/**
 * Refresh the selected native session only. Once an original Turn is known,
 * a temporary read failure holds the composer in that Turn.
 */
export function useControllerTurn(token: string | undefined, threadId: string | null, sessionId?: string | null) {
  const scope = threadId && sessionId ? JSON.stringify([threadId, sessionId]) : null;
  const [read, setRead] = useState<Readback | null>(null);
  const [refresh, setRefresh] = useState(0);
  const known = useRef({ token, turns: new Map<string, ControllerTurn | null>() });
  if (known.current.token !== token) known.current = { token, turns: new Map() };
  const current = scope && read?.scope === scope && read.token === token ? read : null;
  const turn = current?.turn ?? null;

  useEffect(() => {
    if (!scope || !threadId) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    const readTurn = async () => {
      if (pending || abort.signal.aborted) return;
      clearTimeout(timer);
      pending = true;
      try {
        const result = await fetchControllerTurn(token, threadId, abort.signal);
        if (abort.signal.aborted || known.current.token !== token) return;
        if (!result && known.current.turns.get(scope)) throw new Error('managed_turn_unavailable');
        known.current.turns.set(scope, result);
        setRead({ scope, token, turn: result, unavailable: false });
        if (result?.status === 'in_progress' && !result.executionLost) timer = setTimeout(readTurn, 1200);
      } catch {
        if (abort.signal.aborted || known.current.token !== token) return;
        const retained = known.current.turns.get(scope) ?? null;
        setRead({ scope, token, turn: retained, unavailable: retained !== null || !known.current.turns.has(scope) });
        if (retained) timer = setTimeout(readTurn, 2000);
      } finally {
        pending = false;
      }
    };
    void readTurn();
    window.addEventListener('focus', readTurn);
    return () => {
      abort.abort();
      clearTimeout(timer);
      window.removeEventListener('focus', readTurn);
    };
  }, [token, threadId, scope, refresh]);

  const worker = turn?.calls.find(call => call.role === 'worker');
  const deliveryScope = (sequence: number) => JSON.stringify([scope, turn?.turnKey, sequence]);
  const delivery = scope && turn ? {
    scope: worker ? deliveryScope(worker.sequence) : null,
    receipts: (turn.inputs ?? (turn.input ? [turn.input] : [])).map(input => ({
      scope: deliveryScope(input.workerSequence), id: input.operationId,
    })),
  } : undefined;
  const canSend = Boolean(turn?.inputEnabled && !turn.executionLost && turn.status === 'in_progress' && current?.unavailable === false
    && turn.goalActivation?.state !== 'stopped' && worker?.returned === false && (turn.inputHasCapacity ?? !turn.input));
  const send = async (text: string, identity?: DraftSendIdentity) => {
    if (!scope || !threadId || !turn || !worker || !canSend || !identity || identity.scope !== delivery?.scope) {
      throw new Error(t('loopx.controller.changed'));
    }
    if (!text.trim() || new TextEncoder().encode(text).byteLength > 4096) throw new Error(t('loopx.controller.length'));
    try {
      const receipt = await submitControllerText(token, threadId, turn, {
        operationId: identity.id, workerSequence: worker.sequence, text,
      });
      // A new Core supplies the authoritative order, including other writers.
      setRead(previous => previous?.scope === scope && previous.token === token && previous.turn?.turnKey === turn.turnKey
        && previous.turn.inputs === undefined && !previous.turn.input
        ? { ...previous, turn: { ...previous.turn, input: { ...receipt, dispatched: false, text } } }
        : previous);
    } catch (error) {
      if (error instanceof LoopxError && error.code === 'controller_input_queue_full') {
        throw new Error(t('loopx.controller.queueFull'));
      }
      const conflict = error instanceof LoopxError && ['controller_input_occupied', 'controller_input_worker_changed'].includes(error.code ?? '');
      throw new Error(t(conflict ? 'loopx.controller.changed' : 'loopx.controller.retry'));
    } finally {
      setRefresh(value => value + 1);
    }
  };
  const acknowledgeStop = () => {
    if (scope && turn?.goalActivation) {
      const stopped: ControllerTurn = { ...turn, goalActivation: { ...turn.goalActivation, state: 'stopped' } };
      if (known.current.token === token) known.current.turns.set(scope, stopped);
      setRead(previous => previous && previous.scope === scope && previous.token === token && previous.turn?.turnKey === turn.turnKey
        ? { ...previous, turn: { ...previous.turn, goalActivation: stopped.goalActivation } }
        : previous);
    }
    setRefresh(value => value + 1);
  };
  return { turn, worker, canSend, delivery, discovering: Boolean(scope && !current), unavailable: current?.unavailable === true,
    retry: () => setRefresh(value => value + 1), send, acknowledgeStop };
}

export function ControllerTurnNotice({ token, turn, worker, unavailable, retry, acknowledgeStop }:
  Pick<ReturnType<typeof useControllerTurn>, 'turn' | 'worker' | 'unavailable' | 'retry' | 'acknowledgeStop'> & { token: string | undefined }) {
  if (!turn) return unavailable ? <div className="loopx-controller-notice">
    <p role="status">{t('loopx.controller.unavailable')}</p>
    <button className="tool-btn" type="button" onClick={retry}>{t('common.retry')}</button>
  </div> : null;
  const status = unavailable ? t('loopx.controller.unavailable')
    : turn.executionLost ? t('loopx.controller.executionLost')
      : turn.status === 'committed' ? t('loopx.controller.completed')
      : turn.status !== 'in_progress' ? t('loopx.controller.ended')
        : worker?.returned === false ? t('loopx.controller.workerPending')
          : worker?.returned ? t('loopx.controller.workerReturned') : t('loopx.controller.preparing');
  return <div className="loopx-controller-notice">
    <div aria-live="polite">
      {turn.goalActivation?.state === 'stopped' && <p>{t('loopx.controller.stopAccepted')}</p>}
      <p>{status}</p>
      {turn.inputHasCapacity === false && !turn.executionLost && turn.status === 'in_progress'
        && turn.goalActivation?.state !== 'stopped' && <p>{t('loopx.controller.queueFull')}</p>}
    </div>
    <ControllerGoalStop key={turn.turnKey} token={token} turn={turn} onStopped={acknowledgeStop} />
  </div>;
}

function ControllerGoalStop({ token, turn, onStopped }: { token: string | undefined; turn: ControllerTurn; onStopped: () => void }) {
  const [proposal, setProposal] = useState<LifecycleProposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const dialog = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!proposal) return;
    dialog.current?.querySelector<HTMLButtonElement>('.dialog-actions button:first-child')?.focus();
    return () => trigger.current?.focus({ preventScroll: true });
  }, [proposal]);

  const label = t('loopx.controller.stopGoal');
  const run = async (operation: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try { await operation(); }
    catch (cause) {
      if (cause instanceof ActionError && cause.code === 'action_stale') {
        setProposal(null);
        setError(t('loopx.controller.stopChanged'));
      } else {
        setError(cause instanceof ActionError && cause.status === 502 ? t('loopx.coreDown')
          : t('loopx.lifecycle.failed', cause instanceof Error ? cause.message : String(cause)));
      }
    } finally { setBusy(false); }
  };

  const activation = turn.goalActivation;
  return <>
    {activation?.state === 'active' && !turn.executionLost && turn.status === 'in_progress' && <button
      className="tool-btn loopx-controller-stop" ref={trigger} type="button" disabled={busy}
      aria-haspopup="dialog" onClick={() => void run(async () => {
        const preview = await previewLifecycle(token, turn.goalId, 'stop', {
          summary: `${label} · ${activation.title}`, sourceFingerprint: activation.sourceFingerprint,
        });
        if (preview.status !== 'preview_ready') throw new Error(preview.error ?? preview.status);
        setProposal(preview);
      })}>{label}</button>}
    {error && !proposal && <p className="goal-failure" role="alert">{error}</p>}
    {proposal && <div ref={dialog}><Dialog title={label} message={t('loopx.controller.stopScope')}
      confirmLabel={label} confirmDisabled={busy} cancelDisabled={busy}
      onCancel={() => { setProposal(null); setError(null); }}
      onConfirm={() => void run(async () => {
        const applied = await applyLifecycle(token, proposal.proposalId);
        if (applied.stale) {
          throw new ActionError(409, 'action_stale', 'Goal changed');
        }
        if (applied.status !== 'applied') throw new Error(applied.error ?? applied.status);
        setProposal(null);
        onStopped();
      })}>
      <p className="goal-lifecycle-summary">{proposal.summary}</p>
      {error && <p className="goal-failure" role="alert">{error}</p>}
    </Dialog></div>}
  </>;
}

export function ControllerConversation({ turn, children }: { turn: ControllerTurn | null; children: ReactNode }) {
  const [showHistory, setShowHistory] = useState(false);
  if (!turn) return children;
  return <section className="loopx-controller-exchange">
    <details className="loopx-controller-history" onToggle={event => setShowHistory(event.currentTarget.open)}>
      <summary>{t('loopx.controller.history')}</summary>
      {showHistory && <>
        {turn.configuration && <p className="loopx-controller-input-state">
          {t(turn.configuration.iterationContext === 'fresh' ? 'loopx.controller.freshRoles' : 'loopx.controller.resumedRoles')}{' '}
          {t(turn.configuration.operatorInput ? 'loopx.controller.inputConfigured' : 'loopx.controller.inputDisabled')}
        </p>}
        {children}
      </>}
    </details>
    {(turn.inputs ?? (turn.input ? [turn.input] : [])).map(input => {
      const closed = turn.executionLost || turn.status !== 'in_progress';
      const status = input.dispatched
        ? closed ? 'loopx.controller.answerUnknown' : 'loopx.controller.waiting'
        : closed ? 'loopx.controller.endedBeforeDelivery' : 'loopx.controller.saved';
      return <div className="loopx-controller-message" key={input.operationId}>
        {input.text && <div className="row user"><div className="bubble">{input.text}</div></div>}
        {input.answer ? <p className="loopx-controller-answer">{input.answer}</p>
          : <p className="loopx-controller-input-state" role="status">{t(status)}</p>}
      </div>;
    })}
  </section>;
}
