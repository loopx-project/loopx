import assert from 'node:assert/strict';
import { copyFileSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { AgyAdapter } from '../src/adapters/agy.js';
import type { ApprovalDecision, ApprovalRequest } from '../src/adapters/types.js';

const fixture = fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url));
const input = { text: 'Review fixture metadata', images: [] };
const cases = [
  ['current', 'selected'], ['progress', 'selected'], ['partial-progress', 'selected'], ['other-tool', 'selected'],
  ['complete', 'cancelled'], ['withdraw', 'cancelled'], ['revise', 'cancelled'], ['partial-revise', 'cancelled'],
  ['turn', 'cancelled'], ['policy', 'cancelled'],
] as const;

for (const [event, expected] of cases) {
  test(`ACP approval lifecycle follows ${event}`, { timeout: 12000 }, async t => {
    const cwd = mkdtempSync(join(tmpdir(), 'loochat-acp-lifecycle-'));
    t.after(() => rmSync(cwd, { recursive: true, force: true }));
    const adapter = new AgyAdapter([process.execPath, fixture]);
    const session = await adapter.start({ cwd, permissionMode: 'ask' });
    const opened = Promise.withResolvers<ApprovalRequest>();
    const decision = Promise.withResolvers<ApprovalDecision>();
    const progress = Promise.withResolvers<void>();
    let requests = 0;
    const firstInput = event.startsWith('partial-') ? { ...input, text: `${input.text} (partial)` } : input;
    try {
      const first = session.prompt(firstInput, {
        emit(update) { if (update.type === 'tool.update' || update.type === 'tool.end') progress.resolve(); },
        requestApproval(request) { requests++; opened.resolve(request); return decision.promise; },
      });
      const approval = await opened.promise;
      assert.equal(approval.title, 'Review fixture metadata');
      if (event === 'turn') await session.cancel();
      else if (event === 'policy') await session.setPermissionMode!('auto_edit');
      else if (event !== 'current') {
        const marker = join(cwd, 'fixture-approval-step');
        writeFileSync(`${marker}.tmp`, event);
        renameSync(`${marker}.tmp`, marker);
      }
      let abortedBeforeChoosing: boolean | undefined;
      if (expected === 'selected') {
        if (event !== 'current') await progress.promise;
        abortedBeforeChoosing = approval.signal?.aborted;
        decision.resolve({ optionId: 'allow' });
      }
      assert.equal((await first).stopReason, 'end_turn');
      assert.equal(approval.signal?.aborted, true);
      assert.equal(requests, 1);
      decision.resolve({ optionId: 'allow' });

      if (event === 'policy') await session.setPermissionMode!('ask');
      const next = await session.prompt(input, {
        emit() {}, requestApproval: async () => { requests++; return { optionId: 'allow' }; },
      });
      assert.equal(next.stopReason, 'end_turn');
      assert.equal(requests, 2);
      const log = join(cwd, 'fixture-approval-replies.jsonl');
      const evidence = process.env.LOOPX_WORKBENCH_ACP_LIFECYCLE_EVIDENCE;
      if (evidence) copyFileSync(log, join(evidence, `${event}.jsonl`));
      const records = readFileSync(log, 'utf8').trim().split('\n').map(line => JSON.parse(line));
      assert.equal(new Set(records.map(record => record.id)).size, 2);
      const accepted = { outcome: 'selected', optionId: 'allow' };
      assert.deepEqual(records.map(record => record.outcome), [expected === 'selected' ? accepted : { outcome: 'cancelled' }, accepted]);
      if (expected === 'selected') assert.equal(abortedBeforeChoosing, false);
    } finally {
      decision.resolve({ cancelled: true });
      await session.close();
    }
  });
}
