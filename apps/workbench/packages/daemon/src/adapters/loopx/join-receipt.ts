import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { HttpError } from '../../errors.js';
import type { JoinCoreBindingResult } from './core.js';

export interface JoinReceipt {
  threadId: string;
  turnId?: string;
  coreBinding?: JoinCoreBindingResult;
  managedAgentId?: string;
  sessionId?: string;
  delivery?: 'uncertain';
}

const digest = (value: string) => createHash('sha256').update(value).digest('hex');

/** Reserve before thread creation. Only a complete receipt permits replay, even after a restart. */
export function reserveJoin(dataDir: string, requestId: unknown, intent: object) {
  if (typeof requestId !== 'string' || !/^[a-zA-Z0-9_-]{16,128}$/.test(requestId)) {
    throw new HttpError(400, 'Invalid join request ID');
  }
  const dir = join(dataDir, 'loopx-joins');
  const file = join(dir, digest(requestId));
  // Never store a second copy of the prompt or workspace.
  const fingerprint = digest(JSON.stringify([requestId, intent]));
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  try {
    writeFileSync(file, '', { flag: 'wx', mode: 0o600 });
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code !== 'EEXIST') throw err;
    let saved;
    try { saved = JSON.parse(readFileSync(file, 'utf8')); } catch { /* interrupted or still running */ }
    if (!saved?.receipt || saved.checksum !== digest(JSON.stringify([fingerprint, saved.receipt]))) {
      throw new HttpError(409, '无法确认上次创建结果，请先查看此 Goal 的会话列表', { code: 'join_unconfirmed' });
    }
    return { receipt: saved.receipt as JoinReceipt };
  }
  return {
    // Only this request owns the exclusive reservation. Never release it on an uncertain write.
    cancelBeforeCreate() { unlinkSync(file); },
    complete(receipt: JoinReceipt) {
      const checksum = digest(JSON.stringify([fingerprint, receipt]));
      writeFileSync(file + '.tmp', JSON.stringify({ receipt, checksum }), { flag: 'wx', mode: 0o600 });
      renameSync(file + '.tmp', file);
    },
  };
}
