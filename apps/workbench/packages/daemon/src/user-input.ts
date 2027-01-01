import { randomUUID } from 'node:crypto';
import type { UserInputAnswer, UserInputRequest } from './adapters/types.js';
import type { EventType } from './events.js';
import { HttpError } from './errors.js';

export interface InputSubmission {
  inputId: string;
  threadId: string;
  turnId: string;
  request: UserInputRequest;
  answer: UserInputAnswer;
  fromUser: boolean;
}

/** Pending native questions live only as long as their owning turn. The log survives reconnects. */
export class UserInputs {
  private changes = 0;
  get pendingRevision(): number { return this.changes; }

  private pending = new Map<string, { threadId: string; turnId: string; request: UserInputRequest; promise: Promise<UserInputAnswer>; resolve: (answer: UserInputAnswer) => void }>();
  constructor(
    private emit: (threadId: string, turnId: string, type: EventType, data: Record<string, unknown>) => void,
    /** Validate first, persist atomically, then publish after this pending question is retired. */
    private accept?: (submission: InputSubmission) => { answer: UserInputAnswer; publish: () => void },
  ) {}

  waiting(threadId: string): boolean { return this.waitingReason(threadId) !== null; }

  /** The oldest unanswered input determines the next action shown in the thread list. */
  waitingReason(threadId: string): 'question' | 'plan' | null {
    for (const p of this.pending.values()) if (p.threadId === threadId) return p.request.kind ?? 'question';
    return null;
  }

  /** Snapshot of every live unanswered input request across all threads. */
  listPending(): Array<{ inputId: string; threadId: string; turnId: string; request: UserInputRequest }> {
    return [...this.pending.entries()].map(([inputId, p]) => ({
      inputId,
      threadId: p.threadId,
      turnId: p.turnId,
      request: p.request,
    }));
  }

  request(threadId: string, turnId: string, request: UserInputRequest): Promise<UserInputAnswer> {
    // A decision already made is said and done in one event: the log carries the request and its
    // answer together, so a reload shows the record without ever asking about it again.
    if (request.auto) {
      const id = randomUUID();
      this.emit(threadId, turnId, 'input.request', { inputId: id, ...request });
      return Promise.resolve(request.auto);
    }
    if (request.id) {
      const existing = [...this.pending.values()].find(p => p.threadId === threadId && p.turnId === turnId && p.request.id === request.id);
      if (existing) return existing.promise;
    }
    const id = randomUUID();
    let resolve!: (answer: UserInputAnswer) => void;
    const promise = new Promise<UserInputAnswer>(r => { resolve = r; });
    this.pending.set(id, { threadId, turnId, request, promise, resolve });
    this.changes++;
    this.emit(threadId, turnId, 'input.request', { inputId: id, ...request });
    return promise;
  }

  answer(id: string, body: unknown, fromUser = false): boolean {
    const p = this.pending.get(id);
    if (!p) return false;
    const value = body as any;
    const request = p.request;
    let answer: UserInputAnswer;
    if (value?.cancelled === true) answer = { cancelled: true };
    else {
      if (!value?.answers || typeof value.answers !== 'object' || Array.isArray(value.answers)) throw new HttpError(400, '请提供问题答案');
      const answers: Record<string, string[]> = Object.create(null);
      for (const key of Object.keys(value.answers)) if (!request.questions.some(q => q.id === key || q.customFieldId === key)) throw new HttpError(400, '问题不存在');
      const readValues = (key: string, multiple = false): string[] => {
        const values = value.answers[key] ?? [];
        if (!Array.isArray(values) || values.length > 30 || values.some(v => typeof v !== 'string' || !v.trim() || v.length > 8000)) throw new HttpError(400, '答案格式无效');
        if (!multiple && values.length > 1) throw new HttpError(400, '此问题只能选择一个答案');
        return [...new Set(values)] as string[];
      };
      for (const q of request.questions) {
        const values = readValues(q.id, q.multiple);
        const custom = q.customFieldId ? readValues(q.customFieldId) : [];
        if (q.required !== false && !values.length && !custom.length) throw new HttpError(400, '请回答所有问题');
        if (!q.freeText && values.some(v => !q.options.some(o => o.value === v))) throw new HttpError(400, '请选择提供的选项');
        answers[q.id] = values;
        if (q.customFieldId && custom.length) answers[q.customFieldId] = custom;
      }
      answer = { answers };
    }
    const accepted = this.accept?.({ inputId: id, threadId: p.threadId, turnId: p.turnId, request, answer, fromUser });
    // A failed writer must leave the question answerable, without resolving the provider's promise.
    if (!accepted) this.emit(p.threadId, p.turnId, 'input.resolved', { inputId: id, answer });
    this.pending.delete(id);
    this.changes++;
    p.resolve(accepted?.answer ?? answer);
    accepted?.publish();
    return true;
  }

  /** `ended`: the turn ran out under the question (stopped, failed, expired), rather than the user leaving it unanswered. */
  cancel(threadId: string, nativeId?: string, ended = false): void {
    for (const [id, p] of this.pending) {
      if (p.threadId !== threadId || (nativeId !== undefined && p.request.id !== nativeId)) continue;
      this.pending.delete(id);
      this.changes++;
      const answer: UserInputAnswer = { cancelled: true };
      this.emit(p.threadId, p.turnId, 'input.resolved', { inputId: id, answer, ...(ended ? { reason: 'ended' } : {}) });
      p.resolve(answer);
    }
  }
}
