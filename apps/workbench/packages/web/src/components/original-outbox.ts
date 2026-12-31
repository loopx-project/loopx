import { useLayoutEffect, useMemo, useReducer } from 'react';
import { t } from '../i18n';
import { loopxApiPath } from '../loopx/host-url';
import { matchesTurnSteerMarker, type ChatImage, type ManagerMessage } from '../loopx/manager';
import { OriginalReceiptUnknown, sendManagedInstruction, steerOriginalTurn,
  type OriginalConversation } from '../loopx/original-conversations';
import { randomUuid } from '../random-id';
import {
  imageKey,
  isUnstartedTurnSteerFallback,
  ORIGINAL_SEND_RECEIPT_TIMEOUT_MS,
  steerMarker,
  withReceiptTimeout,
  type SteeringUpdate,
} from './OriginalConversationComposer';

type Input = { message: string; images: ChatImage[]; steerTarget?: string };
type Request = Input & {
  admitted?: string; draft?: string; copyOnly?: boolean; imageCount: number;
  id: string; controller: AbortController; failure?: string; imageKey?: string;
  edit?: string; cancel?: boolean; promote?: string; steerFallback?: boolean;
};
type Receipt = Awaited<ReturnType<typeof sendManagedInstruction>>;

// One frozen payload per click. Only Core receipts can turn these into durable turns.
export function useOriginalOutbox(
  target: OriginalConversation | null, token: string | undefined, operatorLinkId: string | undefined,
  events: SteeringUpdate[], history: ManagerMessage[],
  inserted: (turnId: string, update: SteeringUpdate) => void,
  accepted: (request: Request, receipt: Receipt | { turnId: string; status: 'queued' }) => Promise<void>,
  receiptTimeoutMs: number = ORIGINAL_SEND_RECEIPT_TIMEOUT_MS,
) {
  const key = target && JSON.stringify(['loopx.managed.outbox', loopxApiPath(''), target.goalId, target.instance,
    target.agentId, target.sessionId, target.executorId, target.requiredMode, operatorLinkId]);
  const requests = useMemo(() => new Map<string, Request>(), [key, token]);
  const [, render] = useReducer(n => n + 1, 0);

  function save() {
    if (!key) return;
    if (!requests.size) sessionStorage.removeItem(key);
    else sessionStorage.setItem(key, JSON.stringify([...requests.values()].map(row => {
      const { id, message, steerTarget, steerFallback, imageCount, imageKey, edit, cancel, promote, admitted, draft, copyOnly } = row;
      return { id, message, steerTarget, steerFallback, imageCount, imageKey, edit, cancel, promote, admitted, draft, copyOnly };
    })));
  }

  useLayoutEffect(() => {
    if (!key) return;
    try {
      // Read saved writes only from a writable tab store. A reader cannot retire them.
      const saved = sessionStorage.length === 0 || typeof sessionStorage.setItem !== 'function'
        ? [] : JSON.parse(sessionStorage.getItem(key) ?? '[]');
      for (const row of saved) {
        if (typeof row?.message !== 'string' || typeof row.id !== 'string' || !row.id
          || (row.steerTarget !== undefined && typeof row.steerTarget !== 'string')
          || (row.steerFallback !== undefined && typeof row.steerFallback !== 'boolean')
          || (row.admitted !== undefined && (typeof row.admitted !== 'string' || !row.admitted || row.steerTarget))
          || (row.copyOnly !== undefined && row.copyOnly !== true)
          || (row.draft !== undefined && typeof row.draft !== 'string')
          || (row.edit !== undefined && typeof row.edit !== 'string')
          || (row.cancel !== undefined && row.cancel !== true)
          || (row.promote !== undefined && typeof row.promote !== 'string')
          || !Number.isSafeInteger(row.imageCount) || row.imageCount < 0
          || (row.imageKey !== undefined && !/^[a-f0-9]{64}$/.test(row.imageKey))) continue;
        const { id, message, steerTarget, steerFallback, imageCount, imageKey, edit, cancel, promote, admitted, draft, copyOnly } = row;
        requests.set(id, { id, message, steerTarget, steerFallback, imageCount, imageKey, edit, cancel, promote, admitted, draft, copyOnly, controller: new AbortController(), images: [],
          failure: t(row.admitted ? 'loopx.original.queueActionFailed' : row.imageCount ? 'loopx.original.reselectImages' : 'loopx.original.receiptTimeout') });
      }
      if (requests.size) render();
    } catch { /* Storage availability is checked again before dispatch. */ }
    return () => {
      for (const row of requests.values()) row.controller.abort();
      requests.clear();
    };
  }, [requests]);

  function retire(row: Request) {
    row.controller.abort();
    requests.delete(row.id);
    render();
    try { save(); } catch { /* Do not repeat a confirmed write on a storage error. */ }
  }

  useLayoutEffect(() => {
    for (const row of requests.values()) {
      const turn = row.steerTarget;
      if (!turn || row.copyOnly) continue;
      const event = events.find(item => item.turnId === turn && !item.queuedTurnId && item.id === row.id);
      const marker = steerMarker(row.id);
      if (!event && !history.some(item => !item.queueInputCancelled && matchesTurnSteerMarker(item, turn, marker))) continue;
      retire(row);
      if (event) inserted(turn, { ...event, message: row.message, images: row.images, clientIngressId: row.id });
    }
  }, [requests, events, history]);

  async function deliver(row: Request, images = row.images) {
    if (!target || !key || requests.get(row.id) !== row) return;
    if (row.controller.signal.aborted) return;
    const { signal } = row.controller;
    row.failure = undefined;
    render();
    try {
      if (row.admitted) {
        // A failed follow-up can retry its original mutation, never the admitted input.
        await accepted(row, { turnId: row.admitted, status: 'queued' });
        if (!signal.aborted) retire(row);
        return;
      }
      // Let the editor commit before encoding a potentially large attachment list.
      if (row.imageCount !== images.length) throw new Error(t('loopx.original.reselectImages'));
      if (images.length) await new Promise(resolve => setTimeout(resolve, 0));
      if (signal.aborted) return;
      const digest = await imageKey(images);
      if (signal.aborted) return;
      if (row.imageKey && digest !== row.imageKey) throw new Error(t('loopx.original.reselectImages'));
      row.images = images;
      row.imageKey = digest;
      if (images.length) save();
      if (row.steerTarget) {
        const steerTurnId = row.steerTarget;
        try {
          const receipt = await withReceiptTimeout(
            signal,
            receiptTimeoutMs,
            sig => steerOriginalTurn(target, token, steerTurnId, row.message, row.id, sig, images),
          );
          if (signal.aborted) return;
          inserted(steerTurnId, { id: row.id, message: row.message, images, clientIngressId: row.id,
            messageId: receipt.messageId, turnId: steerTurnId });
          retire(row);
          return;
        } catch (steerCause) {
          if (!isUnstartedTurnSteerFallback(steerCause, target)) {
            throw steerCause;
          }
          row.message = row.message || t('images.image');
          row.steerTarget = undefined;
          row.steerFallback = true;
          save();
          render();
        }
      }
      row.message = row.message || t('images.image');
      const receipt = await withReceiptTimeout(
        signal,
        receiptTimeoutMs,
        sig => sendManagedInstruction(target, token, row.message, row.id, sig, images),
      );
      if (signal.aborted) return;
      row.admitted = receipt.turnId;
      if (row.edit || row.cancel || row.promote) save();
      await accepted(row, receipt);
      if (signal.aborted) return;
      retire(row);
    } catch (cause) {
      if (signal.aborted) return;
      try { save(); } catch { /* Keep recovery in memory if tab storage is full. */ }
      row.failure = cause instanceof OriginalReceiptUnknown || cause instanceof TypeError
        ? t('loopx.original.receiptTimeout') : cause instanceof Error && cause.message ? cause.message : t('loopx.original.sendError');
      render();
    }
  }

  function submit(input: Input) {
    if (!key || !target || target.requiredMode === 'read_only') return false;
    const row = { ...input, imageCount: input.images.length, id: randomUuid(), controller: new AbortController() };
    requests.set(row.id, row);
    // Persist the text and required attachment count before clearing the editor.
    // Image bytes never enter session storage. Save their digest before the first POST.
    try { save(); } catch {
      requests.delete(row.id);
      return false;
    }
    void deliver(row);
    return true;
  }

  function change(id: string, action: 'edit' | 'cancel' | 'steer', turnId?: string, text?: string) {
    const row = requests.get(id);
    if (!row || row.admitted || row.steerTarget || row.failure || row.promote || row.cancel) return false;
    if (action === 'steer' && row.steerFallback) return false;
    if (action === 'edit') { row.edit = text; row.draft = undefined; }
    if (action === 'steer') row.promote = turnId;
    if (action === 'cancel') row.cancel = true;
    render();
    try { save(); } catch { /* This request still owns the in-memory edit. */ }
    return true;
  }

  function retry(row: Request, images?: ChatImage[]) {
    if (!row.failure || row.copyOnly || (row.cancel && !row.admitted)) return;
    // A retry owns only the original payload. Unsaved edits belong to the user.
    if (row.draft) {
      const id = randomUuid();
      requests.set(id, { id, message: row.draft, copyOnly: true, images: [], imageCount: 0,
        controller: new AbortController() });
      row.draft = undefined;
      try { save(); } catch { /* Keep the copy in this editor. */ }
    }
    void deliver(row, images);
  }

  return { submit, change, requests, retire, retry };
}
