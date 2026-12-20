import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import type { AddressInfo } from 'node:net';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';
import { AttachmentStore } from '../src/attachments.js';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { BorrowingService } from '../src/borrowing.js';
import { borrowingServer } from '../src/borrowing-server.js';
import { createHttpServer, listenPrivate } from '../src/http.js';
import { PushService, type ChatRecipient } from '../src/push.js';
import { createOwnerCardUrlSigner, verifyCardLinkTicket } from '../src/card-auth.js';
import type { EventType } from '../src/events.js';
const exec = promisify(execFile);
const wait = async (fn: () => boolean | Promise<boolean>) => { for (let i = 0; i < 500; i++) { if (await fn()) return; await new Promise(r => setTimeout(r, 10)); } throw new Error('timed out'); };
const pause = (ms = 150) => new Promise(resolve => setTimeout(resolve, ms));
const MINUTE = 60_000, DAY = 24 * 60 * MINUTE;
/** An instant in December 2026; the quiet hours below are read in UTC. */
const night = (hour: number, minute = 0, day = 8) => Date.UTC(2026, 11, day, hour, minute);
const cardCli = resolve('test/fixtures/fake-lark-card-cli.mjs');
const cardOf = (call: { args: string[] }) => JSON.parse(call.args[call.args.indexOf('--content') + 1]);
const records = async (h: { push: PushService }) => (await h.push.status()).records;
async function setup(options: { executable?: string; timeoutMs?: number; start?: number; timer?: (fire: () => void, ms: number) => () => void; chatRecipient?: ChatRecipient; signOwnerUrl?: ReturnType<typeof createOwnerCardUrlSigner> } = {}, reopen?: { dir: string; threadId: string }) {
  const { start, ...pushOptions } = options;
  const dir = reopen?.dir ?? mkdtempSync(join(tmpdir(), 'loochat-push-'));
  const log = join(dir, 'calls'), config = join(dir, 'config');
  if (!reopen) { writeFileSync(log, ''); writeFileSync(config, '{}'); }
  const store = new Store(dir);
  const adapters = new Map([['claude', new ClaudeAcpAdapter([process.execPath, resolve('test/fixtures/fake-acp.mjs')])]]);
  const manager = new ThreadManager(store, adapters, new Workdirs([dir], join(dir, 'dirs')), new AttachmentStore(dir));
  let now = start ?? Date.now();
  const push = new PushService(store, manager, { executable: resolve('test/fixtures/fake-lark-cli.mjs'), timeoutMs: 1000, retryMs: 1, ...pushOptions,
    env: { ...process.env, FAKE_LARK_LOG: log, FAKE_LARK_CONFIG: config, LOOPX_WORKBENCH_TOKEN: 'secret', LOOPX_WORKBENCH_TOOLS_KEY: 'secret', LOOCHAT_TOKEN: 'secret', LOOCHAT_TOOLS_KEY: 'secret', LOOCHAT_OTHER: 'secret' }, now: () => now });
  const service = new BorrowingService(store, manager, adapters, dir, join(dir, 'tools.sock'));
  const socket = borrowingServer(service); await listenPrivate(socket, service.socket);
  const server = createHttpServer({ manager, push, token: 'test', version: 'test', webDir: null });
  await new Promise<void>(r => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const thread = reopen ? store.getThread(reopen.threadId)! : await manager.createThread({ agent: 'claude', cwd: dir, title: 'Reminder' });
  const calls = () => readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(x => JSON.parse(x));
  const sent = () => calls().filter(x => x.args[0] === 'im');
  const emit = (type: EventType, data: Record<string, unknown> = {}, turnId = 'turn') => (manager as any).emitThreadEvent(thread.id, turnId, type, data);
  const api = (path: string, method = 'GET', body?: unknown) => fetch(base + '/api/push/' + path, { method, headers: { Authorization: 'Bearer test', 'Content-Type': 'application/json' }, ...(body ? { body: JSON.stringify(body) } : {}) });
  const cli = (args: string[], extra = {}) => exec(process.execPath, [resolve('bin/loopx-context'), ...args], { env: { ...process.env, ...service.environment(thread.id), ...extra } });
  return { dir, store, manager, push, service, thread, emit, api, cli, calls, sent, config, base, at: () => now, advance: (ms: number) => { now += ms; }, async close(keepDir = false) {
    push.dispose(); await service.dispose(); await manager.shutdown();
    await new Promise<void>(r => socket.close(() => r())); await new Promise<void>(r => server.close(() => r())); store.close(); if (!keepDir) rmSync(dir, { recursive: true, force: true });
  } };
}
test('push settings persist, test uses bot argv/stdin, safe links, scrubbed environment and metadata only', async () => {
  const h = await setup(); try {
    assert.equal((await (await h.api('settings')).json()).enabled, false);
    assert.equal((await (await h.api('settings')).json()).recipient, 'test-recipient');
    assert.equal((await h.api('settings', 'PUT', { baseUrl: 'https://example.invalid/?token=dummy-secret' })).status, 400);
    assert.equal((await h.api('settings', 'PUT', { enabled: true, baseUrl: 'https://example.invalid' })).status, 200);
    h.emit('turn.started'); h.emit('approval.request', { approvalId: 'a', title: 'private command' });
    await wait(() => h.sent().length === 1);
    const call = h.sent()[0]; assert.deepEqual(call.args.slice(0, 8), ['im', '+messages-send', '--as', 'bot', '--user-id', 'test-recipient', '--markdown', '-']);
    assert.match(call.input, /等你批准/); assert.match(call.input, new RegExp(`/#/thread/${h.thread.id}`)); assert.ok(!call.input.includes('private command'));
    assert.ok(h.calls().every(c => c.credentials.length === 0));
    assert.equal((await h.api('test', 'POST')).status, 202); await wait(() => h.sent().length === 2);
    assert.equal(h.store.hubSetting<any>('push', {}).enabled, true);
    assert.equal((await (await h.api('status?summary=true')).json()).records.length, 1);
    assert.equal((await (await h.api('status')).json()).records.length, 2);
  } finally { await h.close(); }
});
test('live trigger matrix excludes normal completion, historical/terminal/control/cancelled/interrupted/member failures', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true, scheduled: true });
    for (const [i, origin, type, end] of [
      [0, {}, 'turn.done', {}], [1, { imported: true }, 'turn.error', {}], [2, { fromTerminal: true }, 'turn.error', {}],
      [3, { control: true }, 'turn.error', {}], [4, {}, 'turn.done', { stopReason: 'cancelled' }],
      [5, {}, 'turn.error', { code: 'interrupted' }], [6, { coordination: {} }, 'turn.error', {}],
    ] as Array<[number, Record<string, unknown>, EventType, Record<string, unknown>]>) {
      h.emit('turn.started', origin, String(i)); h.emit(type, end, String(i));
    }
    assert.equal((await h.push.status()).records.length, 0);
    h.emit('turn.started', {}, 'error'); h.emit('turn.error', { message: 'private error' }, 'error');
    h.emit('turn.started', { scheduled: true }, 'schedule'); h.emit('turn.done', {}, 'schedule');
    h.emit('turn.started', {}, 'input'); h.emit('input.request', { inputId: 'q' }, 'input');
    h.emit('input.request', { inputId: 'q' }, 'input'); h.emit('input.resolved', { inputId: 'q' }, 'input');
    h.emit('input.request', { inputId: 'p', kind: 'plan' }, 'input');
    await wait(() => h.sent().length === 4);
    assert.deepEqual((await h.push.status()).records.map(r => r.kind), ['plan', 'question', 'scheduled', 'failure']);
    assert.ok(h.sent().every(c => !c.input.includes('private error')));
  } finally { await h.close(); }
});
test('notice and global limits drop excess routine work and retain only twenty records', async () => {
  // Merging is off here, as it was before merging existed: the notice a minute on goes out alone.
  // A test push is urgent now and never dropped for a limit, so briefs are the routine flood.
  const h = await setup(); try {
    h.push.putSettings({ enabled: true, coalesceEnabled: false }); h.manager.notice(h.thread.id, 'hello'); h.manager.notice(h.thread.id, 'again');
    assert.equal((await h.push.status()).dropped, 1);
    h.advance(60001); h.manager.notice(h.thread.id, 'next minute');
    for (let i = 0; i < 30; i++) h.push.brief('evening', { title: `晚报 ${i}`, lines: [], text: `第 ${i} 份` }, `flood-${i}`);
    const status = await h.push.status(); assert.equal(status.dropped, 3); assert.equal(status.records.length, 20);
  } finally { await h.close(); }
});

test('a notice a minute after the last one is past the cooldown and, merging being on, waits for its digest', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true }); h.manager.notice(h.thread.id, 'hello');
    await wait(() => h.sent().length === 1);
    h.advance(60001); h.manager.notice(h.thread.id, 'next minute');
    await pause();
    assert.equal(h.sent().length, 1);
    assert.deepEqual((({ kind, result, reason }) => ({ kind, result, reason }))((await records(h))[0]), { kind: 'notice', result: 'queued', reason: 'coalesced' });
    // Ten minutes after the last message of the thread, the digest carries what waited.
    h.advance(10 * MINUTE); await h.push.settle();
    assert.equal(h.sent().length, 2);
    assert.match(h.sent()[1].input, /^\[LoopX\] 通知汇总 · 1 条\n/); assert.match(h.sent()[1].input, /next minute/);
    assert.ok((await records(h)).every(record => record.result === 'sent' && record.reason === null));
    assert.equal((await h.push.status()).dropped, 0);
  } finally { await h.close(); }
});

for (const restart of ['none', 'before expiry', 'after expiry'] as const) {
  test(`accepted digest delivers each notice once with SQLite restart: ${restart}`, async () => {
    let alarm: { ms: number; fire: () => void } | undefined;
    const timer = (fire: () => void, ms: number) => { alarm = { ms, fire }; return () => { alarm = undefined; }; };
    const start = night(12);
    let h = await setup({ start, timer });
    const reopen = async (at: number) => {
      const source = { dir: h.dir, threadId: h.thread.id };
      await h.close(true);
      h = await setup({ start: at, timer }, source);
    };
    try {
      h.push.putSettings({ enabled: true, recipient: 'first-recipient' });
      h.manager.notice(h.thread.id, 'first notice');
      await h.push.settle();
      h.advance(61_000);
      const second = h.manager.notice(h.thread.id, 'second notice');
      const key = `${h.thread.id}:${second.seq}`;
      assert.equal((await records(h)).find(r => r.key === key)?.reason, 'coalesced');
      assert.equal(h.sent().length, 1);

      if (restart !== 'none') await reopen(start + (restart === 'before expiry' ? 2 : 11) * MINUTE);
      if (restart !== 'after expiry') {
        const remaining = start + 10 * MINUTE - h.at();
        assert.equal(alarm?.ms, remaining);
        assert.equal(h.sent().length, 1);
        h.advance(remaining);
        alarm!.fire();
      }
      await wait(() => h.sent().length === 2);
      await h.push.settle();
      assert.equal((await records(h)).find(r => r.key === key)?.result, 'sent');
      await reopen(start + DAY);
      await h.push.settle();
      const sent = h.sent();
      assert.equal(sent.length, 2);
      assert.match(sent[0].input, /first notice/);
      assert.match(sent[1].input, /通知汇总 · 1 条/);
      assert.match(sent[1].input, /second notice/);
      assert.equal(sent[1].args[sent[1].args.indexOf('--user-id') + 1], 'first-recipient');
      assert.equal(new Set(sent.map(call => call.args.at(-1))).size, 2);
    } finally { await h.close(); }
  });
}

test('a queued digest retains its signed-in recipient across a login change and restart', async () => {
  let h = await setup({ start: night(12) });
  try {
    h.push.putSettings({ enabled: true });
    h.manager.notice(h.thread.id, 'first notice');
    await h.push.settle();
    h.advance(61_000);
    writeFileSync(h.config, JSON.stringify({ openId: 'accepted-recipient' }));
    h.manager.notice(h.thread.id, 'second notice');
    await h.push.settle();
    const source = { dir: h.dir, threadId: h.thread.id };
    const config = h.config;
    await h.close(true);
    writeFileSync(config, JSON.stringify({ openId: 'another-recipient' }));
    h = await setup({ start: night(13) }, source);
    await h.push.settle();
    const sent = h.sent();
    assert.equal(sent.length, 2);
    assert.equal(sent[1].args[sent[1].args.indexOf('--user-id') + 1], 'accepted-recipient');
  } finally { await h.close(); }
});

test('an interrupted digest retries the same payload and key to its original recipient', async () => {
  let h = await setup({ start: night(12) });
  try {
    h.push.putSettings({ enabled: true, cardEnabled: false });
    h.manager.notice(h.thread.id, 'first notice');
    await h.push.settle();
    h.advance(61_000);
    h.manager.notice(h.thread.id, 'second notice');
    writeFileSync(h.config, JSON.stringify({ timeout: true }));
    h.advance(10 * MINUTE);
    void h.push.settle();
    await wait(() => h.sent().length === 2);
    const source = { dir: h.dir, threadId: h.thread.id };
    const config = h.config;
    await h.close(true);
    writeFileSync(config, JSON.stringify({ openId: 'another-recipient' }));
    h = await setup({ start: night(13) }, source);
    await h.push.settle();
    const sent = h.sent();
    assert.equal(sent.length, 3);
    assert.deepEqual(sent[2], sent[1]);
    assert.match(sent[2].input, /second notice/);
    assert.equal(sent[2].args[sent[2].args.indexOf('--user-id') + 1], 'test-recipient');
  } finally { await h.close(); }
});

for (const clear of [true, false]) test(`an overdue digest resumes through quiet hours and can be cleared: ${clear}`, async () => {
  let h = await setup({ start: night(22, 55) });
  try {
    h.push.putSettings({ enabled: true, recipient: 'first-recipient', quietHours: { enabled: true, timeZone: 'UTC' } });
    h.manager.notice(h.thread.id, 'first notice');
    await h.push.settle();
    h.advance(61_000);
    h.manager.notice(h.thread.id, 'second notice');
    h.push.putSettings({ recipient: 'another-recipient' });
    const source = { dir: h.dir, threadId: h.thread.id };
    await h.close(true);
    h = await setup({ start: night(23, 5) }, source);
    assert.equal(h.push.listHeld().count, 1);
    assert.equal(h.sent().length, 1);
    if (clear) h.push.clearHeld();
    await h.close(true);
    h = await setup({ start: night(9, 0, 9) }, source);
    await h.push.settle();
    const sent = h.sent();
    assert.equal(sent.length, clear ? 1 : 2);
    if (!clear) {
      assert.match(sent[1].input, /免打扰期间暂存 · 1 条/);
      assert.match(sent[1].input, /second notice/);
      assert.equal(sent[1].args[sent[1].args.indexOf('--user-id') + 1], 'first-recipient');
    }
  } finally { await h.close(); }
});

for (const mode of ['explicit-recipient', 'signed-in-recipient'] as const) {
  test(`directly held quiet-hours notice survives daemon restart and delivers exactly once at release (${mode})`, async () => {
    let alarm: { ms: number; fire: () => void } | undefined;
    const timer = (fire: () => void, ms: number) => { alarm = { ms, fire }; return () => { alarm = undefined; }; };
    let h = await setup({ start: night(23, 30), timer });
    try {
      const expectedRecipient = mode === 'explicit-recipient' ? 'night-recipient' : 'accepted-recipient';
      if (mode === 'signed-in-recipient') writeFileSync(h.config, JSON.stringify({ openId: 'accepted-recipient' }));
      h.push.putSettings({
        enabled: true,
        ...(mode === 'explicit-recipient' ? { recipient: 'night-recipient' } : { recipient: '' }),
        baseUrl: 'https://example.invalid',
        quietHours: { enabled: true, start: '23:00', end: '08:30', timeZone: 'UTC' },
      });
      const ev = h.manager.notice(h.thread.id, '夜间直接暂存通知');
      const key = `${h.thread.id}:${ev.seq}`;
      await h.push.settle();
      assert.equal(h.sent().length, 0, 'not sent during quiet hours');
      assert.equal(h.push.listHeld().count, 1);
      assert.equal(h.push.listHeld().held[0].key, key);
      assert.equal(h.push.listHeld().held[0].released, false);
      assert.equal((await records(h))[0].reason, 'held_quiet_hours');
      const persistedBeforeRestart = h.store.hubSetting<{ held: Array<{ record: { key: string }; delivery: { recipient: string; dedupeKey: string } }> } | null>('push.pendingDigests', null);
      assert.equal(persistedBeforeRestart?.held.length, 1, 'persisted to SQLite');
      assert.equal(persistedBeforeRestart?.held[0].record.key, key);
      assert.equal(persistedBeforeRestart?.held[0].delivery.recipient, expectedRecipient);
      const stableDedupeKey = persistedBeforeRestart?.held[0].delivery.dedupeKey;
      assert.ok(stableDedupeKey && stableDedupeKey.startsWith('digest-'));

      // Change configured/signed-in recipient before restart to verify original target route is retained.
      const source = { dir: h.dir, threadId: h.thread.id };
      const config = h.config;
      if (mode === 'explicit-recipient') h.push.putSettings({ recipient: 'later-recipient' });
      await h.close(true);
      if (mode === 'signed-in-recipient') writeFileSync(config, JSON.stringify({ openId: 'later-recipient' }));

      // First daemon restart still inside quiet hours: held notification remains queued and unsent.
      h = await setup({ start: night(23, 45), timer }, source);
      await h.push.settle();
      assert.equal(h.sent().length, 0, 'still unsent during quiet hours after restart');
      assert.equal(h.push.listHeld().count, 1, 'held item survives restart');
      assert.equal(h.push.listHeld().held[0].key, key);
      assert.equal(h.push.listHeld().held[0].released, false);
      assert.equal(h.at() + alarm!.ms, night(8, 30, 9), 'release timer re-armed for quiet hours end');

      // Advance clock past quiet hours end and drain: delivered exactly once with intact payload and route.
      h.advance(night(8, 30, 9) - h.at());
      alarm!.fire();
      await wait(() => h.sent().length === 1);
      await h.push.settle();
      assert.equal(h.sent().length, 1);
      assert.match(h.sent()[0].input, /^\[LoopX\] 免打扰期间暂存 · 1 条\n/);
      assert.match(h.sent()[0].input, /夜间直接暂存通知/);
      assert.match(h.sent()[0].input, new RegExp(`打开：https://example\\.invalid/#/thread/${h.thread.id}$`));
      assert.equal(h.sent()[0].args[h.sent()[0].args.indexOf('--user-id') + 1], expectedRecipient);
      assert.equal(h.sent()[0].args.at(-1), stableDedupeKey);
      assert.equal(h.push.listHeld().held[0].released, true);
      assert.equal(h.store.hubSetting('push.pendingDigests', null), null, 'durable pending state cleared after delivery');

      // Second daemon restart after delivery: draining again produces zero duplicate deliveries.
      await h.close(true);
      h = await setup({ start: night(9, 15, 9), timer }, source);
      await h.push.settle();
      assert.equal(h.sent().length, 1, 'zero duplicate deliveries after second restart');
      assert.equal(h.push.listHeld().count, 0);
    } finally { await h.close(); }
  });
}

test('directly held quiet-hours queue honors dedup, urgent bypass, clearHeld and multi-notice accumulation across restarts', async () => {
  let h = await setup({ start: night(23, 10) });
  try {
    h.push.putSettings({ enabled: true, recipient: 'night-recipient', quietHours: { enabled: true, start: '23:00', end: '08:30', timeZone: 'UTC', allowP0: true } });
    // First routine notice is held; immediate burst on same thread is rate-limited (not duplicated in held list).
    h.manager.notice(h.thread.id, '夜间第一条');
    h.manager.notice(h.thread.id, '夜间重复突发');
    // Urgent push still bypasses quiet hours immediately while routine notice stays persisted.
    h.emit('turn.started', {}, 'urgent-night');
    h.emit('approval.request', { approvalId: 'app-night', title: 'private' }, 'urgent-night');
    await wait(() => h.sent().length === 1);
    await h.push.settle();
    assert.match(h.sent()[0].input, /等你批准/);
    assert.equal(h.push.listHeld().count, 1);

    // Restart still in quiet hours, enqueue a second routine notice, then restart again past dawn.
    const source = { dir: h.dir, threadId: h.thread.id };
    await h.close(true);
    h = await setup({ start: night(23, 25) }, source);
    await h.push.settle();
    assert.equal(h.push.listHeld().count, 1);
    h.manager.notice(h.thread.id, '重启后夜间第二条');
    await h.push.settle();
    assert.equal(h.push.listHeld().count, 2);

    await h.close(true);
    h = await setup({ start: night(8, 35, 9) }, source);
    await h.push.settle();
    assert.equal(h.sent().length, 2, '1 urgent during night + 1 combined digest at dawn');
    assert.match(h.sent()[1].input, /^\[LoopX\] 免打扰期间暂存 · 2 条\n/);
    assert.match(h.sent()[1].input, /夜间第一条/);
    assert.match(h.sent()[1].input, /重启后夜间第二条/);
    assert.doesNotMatch(h.sent()[1].input, /夜间重复突发/);

    // Final restart produces zero duplicate deliveries.
    await h.close(true);
    h = await setup({ start: night(9, 0, 9) }, source);
    await h.push.settle();
    assert.equal(h.sent().length, 2);
  } finally { await h.close(); }

  // Clearing a persisted directly held notification before dawn prevents delivery after restart.
  let cleared = await setup({ start: night(23, 30) });
  try {
    cleared.push.putSettings({ enabled: true, recipient: 'night-recipient', quietHours: { enabled: true, timeZone: 'UTC' } });
    cleared.manager.notice(cleared.thread.id, '待清除的夜间通知');
    await cleared.push.settle();
    const source = { dir: cleared.dir, threadId: cleared.thread.id };
    await cleared.close(true);
    cleared = await setup({ start: night(23, 45) }, source);
    assert.equal(cleared.push.listHeld().count, 1);
    cleared.push.clearHeld();
    assert.equal(cleared.store.hubSetting('push.pendingDigests', null), null);
    await cleared.close(true);
    cleared = await setup({ start: night(9, 0, 9) }, source);
    await cleared.push.settle();
    assert.equal(cleared.sent().length, 0);
  } finally { await cleared.close(); }
});

test('an interrupted directly held quiet-hours digest retries once with the same key and recipient across restart', async () => {
  let h = await setup({ start: night(23, 30) });
  try {
    h.push.putSettings({ enabled: true, recipient: 'night-recipient', cardEnabled: false, quietHours: { enabled: true, timeZone: 'UTC' } });
    h.manager.notice(h.thread.id, '清晨中断重试通知');
    await h.push.settle();
    const source = { dir: h.dir, threadId: h.thread.id };
    const config = h.config;
    await h.close(true);

    // Dawn restart encounters timeout mid-delivery; restart again with healthy CLI.
    writeFileSync(config, JSON.stringify({ timeout: true }));
    h = await setup({ start: night(8, 35, 9), timeoutMs: 250 }, source);
    await wait(() => h.sent().length === 1);
    await h.close(true);

    writeFileSync(config, JSON.stringify({ openId: 'other-recipient' }));
    h = await setup({ start: night(8, 40, 9) }, source);
    await h.push.settle();
    const sent = h.sent();
    assert.equal(sent.length, 2);
    assert.deepEqual(sent[1], sent[0], 'exact same payload, recipient and idempotency key retried');
    assert.match(sent[1].input, /清晨中断重试通知/);
    assert.equal(sent[1].args[sent[1].args.indexOf('--user-id') + 1], 'night-recipient');

    await h.close(true);
    h = await setup({ start: night(9, 0, 9) }, source);
    await h.push.settle();
    assert.equal(h.sent().length, 2, 'zero duplicate deliveries after recovery completed');
  } finally { await h.close(); }
});

test('turning push off suppresses persisted in-flight digest recovery across restart and mid-retry while keeping manual test pushes working', async () => {
  let h = await setup({ start: night(23, 30) });
  try {
    assert.equal((await h.api('settings', 'PUT', { enabled: true, recipient: 'night-recipient', cardEnabled: false, quietHours: { enabled: true, timeZone: 'UTC' } })).status, 200);
    h.manager.notice(h.thread.id, '停用前中断的夜间摘要');
    await h.push.settle();
    const source = { dir: h.dir, threadId: h.thread.id };
    const config = h.config;
    await h.close(true);

    // First dawn attempt times out mid-delivery, leaving an in-flight digest persisted in SQLite.
    writeFileSync(config, JSON.stringify({ timeout: true }));
    h = await setup({ start: night(8, 35, 9), timeoutMs: 250 }, source);
    await wait(() => h.sent().length === 1);
    const pendingBeforeDisable = h.store.hubSetting<{ deliveries: Array<{ payload: { key: string } }> } | null>('push.pendingDigests', null);
    assert.equal(pendingBeforeDisable?.deliveries.length, 1, 'in-flight digest persisted before disable');

    // User turns off push via HTTP settings API and reads back disabled from both HTTP and SQLite.
    const saved = await h.api('settings', 'PUT', { enabled: false });
    assert.equal(saved.status, 200);
    assert.equal((await saved.json()).enabled, false);
    assert.equal((await (await h.api('settings')).json()).enabled, false);
    assert.equal(h.store.hubSetting<{ enabled: boolean }>('push', { enabled: true }).enabled, false);
    await h.close(true);

    // Restart with a healthy CLI while push remains disabled: zero retry deliveries and pending digest cleared.
    writeFileSync(config, '{}');
    h = await setup({ start: night(8, 40, 9) }, source);
    await h.push.settle();
    assert.equal(h.sent().length, 1, 'disabled master switch blocks recovered in-flight digest retry');
    assert.equal(h.store.hubSetting('push.pendingDigests', null), null, 'dropped pending digest cleaned up from SQLite');
    assert.deepEqual((await records(h)).slice(0, 1).map(({ result, reason }) => [result, reason]), [['dropped', 'push_disabled']]);

    // Re-enabling push later and restarting does not resurrect the dropped digest.
    assert.equal((await h.api('settings', 'PUT', { enabled: true })).status, 200);
    await h.close(true);
    h = await setup({ start: night(9, 0, 9) }, source);
    await h.push.settle();
    assert.equal(h.sent().length, 1, 're-enabling push does not replay a dropped digest');

    // Manual test push still works when master switch is off.
    assert.equal((await h.api('settings', 'PUT', { enabled: false })).status, 200);
    const manual = h.push.test();
    await wait(() => h.sent().length === 2);
    await wait(() => manual.result === 'sent');
    assert.equal(manual.result, 'sent');
  } finally { await h.close(); }

  // Disabling push between retry attempts halts subsequent retries immediately.
  const midRetry = await setup({ retryMs: 80 });
  try {
    midRetry.push.putSettings({ enabled: true, recipient: 'night-recipient', cardEnabled: false, coalesceEnabled: false });
    writeFileSync(midRetry.config, JSON.stringify({ fail: true }));
    midRetry.manager.notice(midRetry.thread.id, '重试中途停用');
    await wait(() => midRetry.sent().length === 1);
    midRetry.push.putSettings({ enabled: false });
    await midRetry.push.settle();
    await pause(140);
    assert.equal(midRetry.sent().length, 1, 'no second retry after master switch is disabled mid-backoff');
    assert.deepEqual((await records(midRetry)).slice(0, 1).map(({ result, reason }) => [result, reason]), [['dropped', 'push_disabled']]);
  } finally { await midRetry.close(); }
});

test('urgent pushes still go out once routine ones have used the whole hourly allowance', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true });
    for (let i = 0; i < 30; i++) h.push.brief('evening', { title: `晚报 ${i}`, lines: [], text: `第 ${i} 份` }, `flood-${i}`);
    await wait(() => h.sent().length === 30);
    const over = h.push.brief('evening', { title: '晚报 30', lines: [], text: '第 30 份' }, 'flood-30')!;
    assert.equal(over.result, 'dropped'); assert.equal(over.reason, 'hourly_rate_limit');
    h.emit('turn.started', {}, 'urgent'); h.emit('turn.error', { message: 'private error' }, 'urgent');
    h.emit('turn.started', {}, 'ask'); h.emit('input.request', { inputId: 'q' }, 'ask');
    h.push.test();
    await wait(() => h.sent().length === 33);
    assert.deepEqual((await records(h)).slice(0, 3).map(record => [record.kind, record.result]), [['test', 'sent'], ['question', 'sent'], ['failure', 'sent']]);
    assert.equal((await h.push.status()).dropped, 1);
    assert.ok(h.sent().slice(30).every(call => !call.input.includes('private error')));
  } finally { await h.close(); }
});
for (const mode of ['fail', 'timeout']) test(`push ${mode} retries twice with identical idempotency key`, async () => {
  const h = await setup({ timeoutMs: mode === 'timeout' ? 250 : 1000 }); try {
    writeFileSync(h.config, JSON.stringify({ [mode]: true })); h.push.test();
    await wait(() => h.sent().length === 3); await wait(async () => (await h.push.status()).records[0].result === 'failed');
    assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1);
    assert.ok(!(await h.push.status()).records[0].reason!.includes('untrusted'));
  } finally { await h.close(); }
});
test('missing CLI and unavailable bot are explicit and never send; restart never replays history', async () => {
  const h = await setup({ executable: '/nonexistent/lark-cli' }); try {
    assert.equal((await h.push.status()).cli, false); h.push.test();
    await wait(async () => (await h.push.status()).records[0].result === 'failed'); assert.equal(h.sent().length, 0);
  } finally { await h.close(); }
  const j = await setup(); try {
    writeFileSync(j.config, '{"ready":false}'); j.push.test();
    await wait(async () => (await j.push.status()).records[0].result === 'failed'); assert.equal(j.sent().length, 0);
    j.push.dispose(); const fresh = new PushService(j.store, j.manager); fresh.dispose();
  } finally { await j.close(); }
});
test('real notify CLI authenticates its own thread, enforces Unicode length, accepts stdin and marks unread', async () => {
  const h = await setup(); try {
    const file = join(h.dir, 'notice'); writeFileSync(file, 'hello'); await h.cli(['notify', '--text-file', file]);
    assert.equal(h.store.getThread(h.thread.id)?.unread, true); assert.equal(h.store.listEventsOfType(h.thread.id, 'agent.notice')[0].data.text, 'hello');
    await assert.rejects(h.cli(['notify', '--text-file', file], { LOOPX_WORKBENCH_TOOLS_KEY: 'wrong' }), /credentials/);
    const fromStdin = await new Promise<string>((resolveInput, reject) => {
      const child = execFile(process.execPath, [resolve('bin/loopx-context'), 'notify', '--text-file', '-'], { env: { ...process.env, ...h.service.environment(h.thread.id) } }, (error, stdout) => error ? reject(error) : resolveInput(stdout));
      child.stdin!.end('stdin notice');
    });
    assert.equal(JSON.parse(fromStdin).data.text, 'stdin notice');
    writeFileSync(file, ' '); await assert.rejects(h.cli(['notify', '--text-file', file]), /1–500/);
    writeFileSync(file, '😀'.repeat(501)); await assert.rejects(h.cli(['notify', '--text-file', file]), /1–500/);
    writeFileSync(file, '😀'.repeat(500)); await h.cli(['notify', '--text-file', file]);
    await assert.rejects(h.service.command('operator', { op: 'notify', text: 'bad' }), /thread-scoped/);
    assert.equal(h.sent().length, 0);
  } finally { await h.close(); }
});

test('a background question neither waits nor fails out loud', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true, waiting: true, failure: true });
    h.emit('turn.started', { background: true });
    h.emit('approval.request', { approvalId: 'a' });
    h.emit('input.request', { inputId: 'i' });
    h.emit('turn.error', { message: 'the naming agent hung' });
    await new Promise(r => setTimeout(r, 150));
    assert.equal(h.sent().length, 0, 'nothing a background turn does is pushed');
  } finally { await h.close(); }
});

test('category switches, quiet completion and imported waiting do not enqueue; notices use explicit agent attribution', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true, waiting: false, failure: false, notice: false, scheduled: false });
    h.emit('turn.started'); h.emit('approval.request', { approvalId: 'a' }); h.emit('turn.error'); h.manager.notice(h.thread.id, 'muted');
    h.emit('turn.started', { scheduled: true }); h.emit('turn.done');
    assert.equal((await h.push.status()).records.length, 0);
    h.push.putSettings({ waiting: true, scheduled: true, notice: true });
    h.emit('turn.started', { imported: true }, 'historical'); h.emit('input.request', { inputId: 'old' }, 'historical');
    h.emit('turn.started', { scheduled: true }, 'quiet'); h.emit('turn.done', { quiet: true }, 'quiet');
    assert.equal((await h.push.status()).records.length, 0);
    h.manager.notice(h.thread.id, 'Read this'); await wait(() => h.sent().length === 1);
    assert.match(h.sent()[0].input, /通知你/); assert.match(h.sent()[0].input, /来自 agent：Read this/);
    assert.ok(!h.sent()[0].input.includes('打开：'));
  } finally { await h.close(); }
});

test('quiet hours hold routine pushes for one digest when they end; urgent ones pass, or wait too when told to', async () => {
  const h = await setup({ start: night(23, 30) }); try {
    h.push.putSettings({ enabled: true, scheduled: true, baseUrl: 'https://example.invalid', quietHours: { enabled: true, timeZone: 'UTC' } });
    h.emit('turn.started', { scheduled: true }, 'night'); h.emit('turn.done', {}, 'night');
    h.manager.notice(h.thread.id, '夜间的一条通知');
    await pause();
    assert.equal(h.sent().length, 0, 'nothing rings at night');
    let held = h.push.listHeld();
    assert.deepEqual(held.held.map(item => [item.kind, item.released, item.threadId === h.thread.id]), [['notice', false, true], ['scheduled', false, true]], 'newest first');
    assert.match(held.held[0].summary, /通知你 · Reminder：夜间的一条通知/); assert.equal(held.held[0].title, 'Reminder');
    assert.equal(held.held[0].at, new Date(night(23, 30)).toISOString());
    assert.ok((await records(h)).every(record => record.result === 'queued' && record.reason === 'held_quiet_hours'));
    h.push.test(); await wait(() => h.sent().length === 1);
    assert.match(h.sent()[0].input, /测试推送/, 'an urgent push passes');
    h.push.putSettings({ quietHours: { allowP0: false } });
    h.push.test(); await pause();
    assert.equal(h.sent().length, 1, 'told to wait, an urgent push waits too');
    h.push.putSettings({ quietHours: { allowP0: true } });
    h.advance(night(8, 29, 9) - night(23, 30)); await h.push.settle();
    assert.equal(h.sent().length, 1, '08:29 is still night');
    h.advance(MINUTE); await h.push.settle();
    assert.equal(h.sent().length, 2, '08:30 sends one digest, and only one');
    assert.match(h.sent()[1].input, /^\[LoopX\] 免打扰期间暂存 · 3 条\n/); assert.match(h.sent()[1].input, /夜间的一条通知/); assert.match(h.sent()[1].input, /\/#\/desk/);
    assert.ok((await records(h)).every(record => record.result === 'sent' && record.reason === null));
    held = h.push.listHeld();
    assert.equal(held.count, 3); assert.ok(held.held.every(item => item.released), 'still there to read');
    assert.deepEqual(h.push.clearHeld(), { held: [], count: 0 });
    h.advance(DAY); await h.push.settle();
    assert.equal(h.sent().length, 2, 'a digest once sent is not sent again');
  } finally { await h.close(); }
});

test('quiet hours, coalescing and cards are optional settings with defaults and checked clock values; the held list is the token\'s to read or clear', async () => {
  const h = await setup({ start: night(15, 30) }); try {
    const before = await (await h.api('settings')).json();
    assert.deepEqual(before.quietHours, { enabled: false, start: '23:00', end: '08:30', allowP0: true });
    assert.deepEqual([before.coalesceEnabled, before.cardEnabled], [true, true]);
    for (const body of [
      { quietHours: 'yes' }, { quietHours: [] }, { quietHours: { enabled: 1 } }, { quietHours: { allowP0: 'no' } },
      { quietHours: { start: '24:00' } }, { quietHours: { end: '8:30' } }, { quietHours: { start: '08:60' } },
      { quietHours: { start: '23:30', end: '23:30' } }, { quietHours: { timeZone: 'Mars/Olympus' } }, { quietHours: { timeZone: 8 } },
      { coalesceEnabled: 'on' }, { cardEnabled: 1 },
    ]) {
      const refused = await h.api('settings', 'PUT', body);
      assert.equal(refused.status, 400, JSON.stringify(body));
    }
    assert.deepEqual(await (await h.api('settings')).json(), before, 'a refused change saves nothing');
    const saved = await h.api('settings', 'PUT', { enabled: true, quietHours: { enabled: true, timeZone: 'Asia/Shanghai' }, coalesceEnabled: false });
    assert.equal(saved.status, 200);
    const quiet = { enabled: true, start: '23:00', end: '08:30', allowP0: true, timeZone: 'Asia/Shanghai' };
    assert.deepEqual((await saved.json()).quietHours, quiet);
    assert.deepEqual((await (await h.api('settings', 'PUT', { quietHours: { start: '22:30', allowP0: false } })).json()).quietHours, { ...quiet, start: '22:30', allowP0: false }, 'one part changes and the rest stays');
    assert.equal((await h.api('settings', 'PUT', { waiting: false, scheduled: true })).status, 200);
    const read = await (await h.api('settings')).json();
    assert.deepEqual([read.quietHours, read.coalesceEnabled, read.cardEnabled, read.waiting, read.scheduled], [{ ...quiet, start: '22:30', allowP0: false }, false, true, false, true], 'a save of the older settings keeps what it does not name');
    assert.equal((await (await h.api('settings', 'PUT', { quietHours: { timeZone: '' } })).json()).quietHours.timeZone, undefined, 'an empty zone is the daemon\'s own');

    assert.equal((await fetch(h.base + '/api/push/held')).status, 401);
    assert.equal((await fetch(h.base + '/api/push/held', { method: 'DELETE' })).status, 401);
    assert.equal((await h.api('held', 'POST')).status, 404);
    assert.deepEqual(await (await h.api('held')).json(), { held: [], count: 0 });
    // 15:30 UTC is 23:30 in Shanghai: inside 22:30–08:30 there.
    const notice = h.manager.notice(h.thread.id, '晚上的一条通知'); await pause();
    const clock = new Date(night(15, 30)).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    const list = await (await h.api('held')).json();
    assert.equal(list.count, 1);
    assert.deepEqual(list.held[0], { key: `${h.thread.id}:${notice.seq}`, at: new Date(night(15, 30)).toISOString(), kind: 'notice', threadId: h.thread.id, title: 'Reminder',
      summary: `${clock} 通知你 · Reminder：晚上的一条通知`, released: false });
    assert.equal((await (await h.api('status')).json()).records[0].reason, 'held_quiet_hours');
    assert.deepEqual(await (await h.api('held', 'DELETE')).json(), { held: [], count: 0 });
    assert.deepEqual(await (await h.api('held')).json(), { held: [], count: 0 });
    assert.deepEqual((({ result, reason }) => [result, reason])((await records(h))[0]), ['dropped', 'held_cleared']);
    h.advance(DAY); await h.push.settle();
    assert.equal(h.sent().length, 0, 'a cleared push is never sent');
  } finally { await h.close(); }
});

test('routine pushes of one thread inside the merge window become one digest, eight lines at most; switched off, each goes alone', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true, scheduled: true, baseUrl: 'https://example.invalid' });
    for (let n = 0; n < 10; n++) { h.manager.notice(h.thread.id, `第 ${n} 条`); h.advance(MINUTE + 1000); }
    await wait(() => h.sent().length === 1); await pause();
    assert.match(h.sent()[0].input, /通知你 · Reminder/); assert.match(h.sent()[0].input, /来自 agent：第 0 条/);
    assert.equal(h.sent().length, 1, 'ten notices in ten minutes: one message so far');
    await h.push.settle();
    assert.equal(h.sent().length, 2);
    const digest = h.sent()[1].input.split('\n');
    assert.equal(digest[0], '[LoopX] 通知汇总 · 9 条');
    assert.equal(digest.length, 11, 'eight lines, the count of the rest, and the link');
    assert.match(digest[1], /：第 2 条$/); assert.match(digest[8], /：第 9 条$/); assert.equal(digest[9], '另有 1 条');
    assert.equal(digest[10], `打开：https://example.invalid/#/thread/${h.thread.id}`);
    assert.equal((await h.push.status()).dropped, 0, 'nothing was dropped, only gathered');
    // Eight minutes after that digest is inside its merge span. Forty minutes on is news again.
    h.advance(8 * MINUTE); h.manager.notice(h.thread.id, 'again soon');
    assert.equal((await records(h))[0].reason, 'coalesced');
    h.advance(32 * MINUTE); h.manager.notice(h.thread.id, 'much later');
    await wait(() => h.sent().length === 4);
    assert.match(h.sent()[2].input, /^\[LoopX\] 通知汇总 · 1 条\n/); assert.match(h.sent()[2].input, /again soon/);
    assert.match(h.sent()[3].input, /来自 agent：much later/);
    // Scheduled completions of different threads share one bucket, and a digest of several opens the desk.
    const other = await h.manager.createThread({ agent: 'claude', cwd: h.dir, title: '另一个会话' });
    const run = (threadId: string, turnId: string) => { (h.manager as any).emitThreadEvent(threadId, turnId, 'turn.started', { scheduled: true }); (h.manager as any).emitThreadEvent(threadId, turnId, 'turn.done', {}); };
    run(h.thread.id, 's1'); h.advance(1000); run(other.id, 's2'); h.advance(1000); run(h.thread.id, 's3');
    await wait(() => h.sent().length === 5);
    h.advance(10 * MINUTE); await h.push.settle();
    assert.equal(h.sent().length, 6);
    assert.match(h.sent()[5].input, /^\[LoopX\] 通知汇总 · 2 条\n/); assert.match(h.sent()[5].input, /定时任务完成 · 另一个会话/);
    assert.equal(h.sent()[5].input.split('\n').at(-1), '打开：https://example.invalid/#/desk');
    h.push.putSettings({ coalesceEnabled: false });
    h.advance(MINUTE); run(h.thread.id, 's4'); h.advance(MINUTE); run(h.thread.id, 's5');
    await wait(() => h.sent().length === 8);
    assert.ok(h.sent().slice(6).every(call => /^\[LoopX\] 定时任务完成 · Reminder\n/.test(call.input)));
  } finally { await h.close(); }
});

test('one timer asks for a digest when its merge span ends, and for the release of held pushes when quiet hours end', async () => {
  const armed: Array<{ ms: number; fire: () => void; cancelled: boolean }> = [];
  const h = await setup({ start: night(22), timer: (fire, ms) => { const entry = { ms, fire, cancelled: false }; armed.push(entry); return () => { entry.cancelled = true; }; } }); try {
    h.push.putSettings({ enabled: true, quietHours: { enabled: true, timeZone: 'UTC' } });
    h.manager.notice(h.thread.id, '十点的一条'); await wait(() => h.sent().length === 1);
    h.advance(MINUTE); h.manager.notice(h.thread.id, '十点零一的一条'); await pause();
    assert.equal(h.sent().length, 1);
    const digest = armed.at(-1)!;
    assert.equal(h.at() + digest.ms, night(22, 10), 'asked for ten minutes after the last message of the thread');
    assert.ok(armed.slice(0, -1).every(entry => entry.cancelled), 'each new ask replaces the one before it');
    h.advance(9 * MINUTE); digest.fire(); await wait(() => h.sent().length === 2);
    assert.match(h.sent()[1].input, /^\[LoopX\] 通知汇总 · 1 条\n/);
    h.advance(night(23, 30) - night(22, 10)); h.manager.notice(h.thread.id, '夜里的一条'); await pause();
    assert.equal(h.sent().length, 2); assert.equal(h.push.listHeld().count, 1);
    const release = armed.at(-1)!;
    assert.equal(h.at() + release.ms, night(8, 30, 9), 'asked for at the end of the night');
    h.advance(release.ms); release.fire(); await wait(() => h.sent().length === 3);
    assert.match(h.sent()[2].input, /^\[LoopX\] 免打扰期间暂存 · 1 条\n/);
    assert.equal(h.push.listHeld().held[0].released, true);
  } finally { await h.close(); }
});

test('where the CLI takes cards, a push goes as a card colored by what it is, with no address in it, and no markdown after it', async () => {
  const h = await setup({ executable: cardCli }); try {
    h.push.putSettings({ enabled: true, scheduled: true, baseUrl: 'https://example.invalid' });
    h.emit('turn.started', {}, 'a'); h.emit('approval.request', { approvalId: 'a', title: 'private command' }, 'a');
    await wait(() => h.sent().length === 1);
    const call = h.sent()[0], [record] = await records(h);
    assert.deepEqual(call.args, ['im', '+messages-send', '--as', 'bot', '--user-id', 'test-recipient', '--content', call.args[7], '--msg-type', 'interactive', '--idempotency-key', record.key]);
    assert.equal(call.input, '', 'a card travels as its JSON, not on stdin');
    const card = cardOf(call);
    assert.equal(card.schema, '2.0');
    assert.deepEqual([card.header.template, card.header.title.content, card.header.text_tag_list[0].text.content], ['orange', 'Reminder', '等你批准']);
    assert.equal(card.header.subtitle.content, `claude · ${new Date(Date.parse(record.at)).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`);
    assert.ok(!JSON.stringify(card).includes('private command'), 'what is waited for stays inside LoopX');
    assert.equal(card.body.elements[0].columns[0].elements[0].behaviors[0].default_url, `https://example.invalid/#/thread/${h.thread.id}`);
    assert.equal(h.calls().filter(c => c.args[0] === 'help').length, 1, 'the CLI is asked once');
    h.emit('turn.started', {}, 'f'); h.emit('turn.error', { message: 'private error' }, 'f');
    h.emit('turn.started', { scheduled: true }, 's'); h.emit('turn.done', {}, 's');
    h.manager.notice(h.thread.id, '联系 second@example.com 即可');
    await wait(() => h.sent().length === 4);
    assert.deepEqual(h.sent().map(c => c.args[6]), Array(4).fill('--content'), 'cards, and no markdown after them');
    assert.deepEqual(h.sent().map(c => cardOf(c).header.template), ['orange', 'red', 'green', 'blue']);
    assert.deepEqual(h.sent().map(c => cardOf(c).header.text_tag_list[0].text.content), ['等你批准', '一轮失败', '定时任务完成', '通知你']);
    assert.equal(cardOf(h.sent()[3]).body.elements[0].content, '联系 [email] 即可', 'the address is gone before anything is sent');
    assert.ok(h.sent().every(c => !c.args[7].includes('@') && Buffer.byteLength(c.args[7]) <= 28 * 1024));
    assert.ok((await records(h)).every(record => record.result === 'sent'));
  } finally { await h.close(); }
});

test('a CLI that refuses the card gets markdown under the same key; one without cards, or cards switched off, is never asked to send one', async () => {
  const refused = await setup({ executable: cardCli }); try {
    refused.push.putSettings({ enabled: true }); writeFileSync(refused.config, JSON.stringify({ rejectCards: true }));
    refused.push.test(); await wait(() => refused.sent().length === 2);
    assert.deepEqual(refused.sent().map(c => c.args[6]), ['--content', '--markdown']);
    assert.equal(new Set(refused.sent().map(c => c.args.at(-1))).size, 1, 'one key: a retry cannot post twice');
    assert.deepEqual(refused.sent()[1].args.slice(0, 8), ['im', '+messages-send', '--as', 'bot', '--user-id', 'test-recipient', '--markdown', '-']);
    assert.equal((await records(refused))[0].result, 'sent');
  } finally { await refused.close(); }
  const plain = await setup({ executable: cardCli }); try {
    plain.push.putSettings({ enabled: true }); writeFileSync(plain.config, JSON.stringify({ cards: false }));
    plain.push.test(); await wait(() => plain.sent().length === 1);
    assert.equal(plain.sent()[0].args[6], '--markdown', 'a CLI whose help has no card sends markdown, as before');
  } finally { await plain.close(); }
  const off = await setup({ executable: cardCli }); try {
    off.push.putSettings({ enabled: true, cardEnabled: false }); off.push.test(); await wait(() => off.sent().length === 1);
    assert.equal(off.sent()[0].args[6], '--markdown');
    assert.equal(off.calls().some(c => c.args[0] === 'help'), false, 'not even asked');
  } finally { await off.close(); }
});

test('content Feishu refuses goes out as the bare line; an address alone never gets that far', async () => {
  const h = await setup({ executable: cardCli }); try {
    h.push.putSettings({ enabled: true, baseUrl: 'https://example.invalid' }); writeFileSync(h.config, JSON.stringify({ refuse: 'secret-marker' }));
    h.manager.notice(h.thread.id, 'has secret-marker inside');
    await wait(() => h.sent().length === 3);
    assert.deepEqual(h.sent().map(c => c.args[6]), ['--content', '--markdown', '--markdown']);
    assert.match(h.sent()[1].input, /来自 agent：has secret-marker inside/, 'markdown is tried after the card');
    assert.equal(h.sent()[2].input, `[LoopX] 通知你\n打开：https://example.invalid/#/thread/${h.thread.id}`, 'then the bare line: no title, no agent text');
    assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1);
    assert.equal((await records(h))[0].result, 'sent');
    // Refused every time: three attempts, then a record that says why, without a word of the CLI.
    writeFileSync(h.config, JSON.stringify({ refuse: 'LoopX' }));
    const stuck = h.push.test(); await wait(() => stuck.result === 'failed');
    assert.equal(h.sent().length, 6);
    assert.match(h.sent()[4].input, /^\[LoopX\] 测试推送 · LoopX\nLoopX · \d\d:\d\d$/);
    assert.equal(h.sent()[5].input, '[LoopX] 测试推送\n请打开 LoopX 查看。');
    assert.equal((await records(h))[0].reason, 'content_rejected');
  } finally { await h.close(); }
  const card = await setup({ executable: cardCli }); try {
    card.push.putSettings({ enabled: true }); card.manager.notice(card.thread.id, '联系 a.b+c@x-y.example.com 即可');
    await wait(() => card.sent().length === 1); await pause();
    assert.equal(card.sent().length, 1, 'the address was [email] before anything left');
    assert.ok(card.sent()[0].args[7].includes('[email]') && !card.sent()[0].args[7].includes('@'));
  } finally { await card.close(); }
  const plain = await setup(); try {
    plain.push.putSettings({ enabled: true }); plain.manager.notice(plain.thread.id, '联系 a.b+c@x-y.example.com 即可');
    await wait(() => plain.sent().length === 1);
    assert.match(plain.sent()[0].input, /来自 agent：联系 \[email\] 即可/); assert.ok(!plain.sent()[0].input.includes('@'), 'on the markdown road too');
  } finally { await plain.close(); }
});

test('when the CLI says nothing of why it refused the card and then the markdown, the bare line is still the last try', async () => {
  // The refusal of a card is recognized by its code; a CLI that prints none must not cost the push.
  const h = await setup({ executable: cardCli }); try {
    h.push.putSettings({ enabled: true, baseUrl: 'https://example.invalid' }); writeFileSync(h.config, JSON.stringify({ rejectCards: true, refuseQuietly: 'quiet-marker' }));
    h.manager.notice(h.thread.id, 'has quiet-marker inside');
    await wait(() => h.sent().length === 3); await wait(async () => (await records(h))[0].result === 'sent');
    assert.deepEqual(h.sent().map(c => c.args[6]), ['--content', '--markdown', '--markdown']);
    assert.match(h.sent()[1].input, /来自 agent：has quiet-marker inside/);
    assert.equal(h.sent()[2].input, `[LoopX] 通知你\n打开：https://example.invalid/#/thread/${h.thread.id}`, 'the third try carries none of the refused text');
    assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1, 'one key for all three');
    const record = (await records(h))[0];
    assert.deepEqual([record.result, record.reason], ['sent', null]);
    assert.equal((await h.push.status()).dropped, 0);
    await pause();
    assert.equal(h.sent().length, 3);
  } finally { await h.close(); }
});

test('an idempotency key stays within the fifty characters Feishu takes, and is the same on every try', async () => {
  // A snooze wake is named by its thread and by the moment it was set for: sixty-eight characters as written.
  const h = await setup(); try {
    h.push.putSettings({ enabled: true }); writeFileSync(h.config, JSON.stringify({ fail: true }));
    h.push.snoozeWake(h.thread.id, '2026-12-08T09:30:00.000Z');
    await wait(() => h.sent().length === 3); await pause();
    const keys = new Set(h.sent().map(c => c.args.at(-1)!));
    assert.equal(keys.size, 1, 'one key for all three tries');
    const key = [...keys][0];
    assert.equal(key.length, 50); assert.match(key, /^k-[0-9a-f]{48}$/);
    writeFileSync(h.config, '{}');
    // Another moment is another key; a key that already fits goes as it is.
    h.push.snoozeWake(h.thread.id, '2026-12-09T09:30:00.000Z'); const test = h.push.test();
    await wait(() => h.sent().length === 5);
    assert.equal(h.sent()[3].args.at(-1)!.length, 50); assert.notEqual(h.sent()[3].args.at(-1), key);
    assert.equal(h.sent()[4].args.at(-1), test.key); assert.equal(test.key.length, 36);
  } finally { await h.close(); }
});

test('when the chat reports giving up, only a push that stood back for it is said: one that went out is not repeated, nor is a wait settled meanwhile', async () => {
  // The connection down, the chat does not cover: the push went out itself, and a failed attempt of the chat's own adds nothing.
  const own = await setup({ chatRecipient: () => null }); try {
    own.push.putSettings({ enabled: true });
    own.emit('turn.started', {}, 'ask'); own.emit('input.request', { inputId: 'q' }, 'ask');
    await wait(() => own.sent().length === 1);
    own.push.coverFailed(own.store.listEventsOfType(own.thread.id, 'input.request')[0]); await pause();
    assert.equal(own.sent().length, 1, 'a push that went out is not said twice');
    assert.equal((await own.push.status()).records.length, 1);
  } finally { await own.close(); }
  const chat = await setup({ chatRecipient: () => 'test-recipient' }); try {
    chat.push.putSettings({ enabled: true });
    chat.emit('turn.started', {}, 'first'); chat.emit('input.request', { inputId: 'q' }, 'first');
    const settled = chat.store.listEventsOfType(chat.thread.id, 'input.request')[0];
    await chat.push.settle();
    assert.deepEqual((({ result, reason }) => [result, reason])((await records(chat))[0]), ['dropped', 'covered_by_feishu_chat']);
    // The person answered before the chat gave up: nothing is left to say.
    chat.emit('input.resolved', { inputId: 'q' }, 'first');
    chat.push.coverFailed(settled); await pause();
    assert.equal(chat.sent().length, 0, 'a wait settled meanwhile is not news');
    // A wait still open is the push's after all, and is said once however often the chat reports.
    chat.emit('turn.started', {}, 'second'); chat.emit('input.request', { inputId: 'r' }, 'second');
    const open = chat.store.listEventsOfType(chat.thread.id, 'input.request').find(e => e.data.inputId === 'r')!;
    assert.equal(chat.sent().length, 0);
    chat.push.coverFailed(open);
    await wait(() => chat.sent().length === 1); await wait(async () => (await records(chat))[0].result === 'sent');
    chat.push.coverFailed(open); await pause();
    assert.equal(chat.sent().length, 1);
    assert.match(chat.sent()[0].input, /等你回答 · Reminder/);
    assert.deepEqual((await chat.push.status()).records.slice(0, 2).map(({ kind, result, reason }) => [kind, result, reason]), [['question', 'sent', null], ['question', 'dropped', 'covered_by_feishu_chat']]);
  } finally { await chat.close(); }
});

for (const late of [10 * MINUTE, 31 * MINUTE]) test(`an urgent push ${late === 10 * MINUTE ? 'at the moment a digest is due' : 'after its window closed without it'} costs the digest nothing`, async () => {
  // The urgent push asks for the timer itself, which replaces the one the digest had asked for.
  const armed: Array<{ ms: number; fire: () => void; cancelled: boolean }> = [];
  const h = await setup({ timer: (fire, ms) => { const entry = { ms, fire, cancelled: false }; armed.push(entry); return () => { entry.cancelled = true; }; } }); try {
    h.push.putSettings({ enabled: true });
    h.manager.notice(h.thread.id, '第一条'); await wait(() => h.sent().length === 1);
    h.advance(MINUTE); h.manager.notice(h.thread.id, '等一会的'); await pause();
    assert.equal(h.sent().length, 1, 'the second waits for its digest');
    const asks = armed.length;
    h.advance(late - MINUTE);
    h.push.test(); await wait(() => h.sent().length === 2);
    const ask = armed.at(-1)!;
    assert.ok(armed.length > asks && ask.ms === 0, `the digest's moment is asked for at once, not ${ask.ms} ms from now`);
    ask.fire(); await wait(() => h.sent().length === 3);
    assert.match(h.sent()[2].input, /^\[LoopX\] 通知汇总 · 1 条\n/); assert.match(h.sent()[2].input, /等一会的/);
    assert.ok((await records(h)).every(record => record.result === 'sent'));
  } finally { await h.close(); }
});

test('a failure the chat gives up on long after is news, and costs a newer turn of the thread nothing of what it waits for', async () => {
  const h = await setup({ chatRecipient: () => 'test-recipient' }); try {
    h.push.putSettings({ enabled: true });
    h.emit('turn.started', {}, 'old'); h.emit('input.request', { inputId: 'q' }, 'old'); h.emit('turn.error', { message: 'private error' }, 'old');
    // A newer turn of the same thread is waiting by the time word comes that the chat could not say the old one's failure.
    h.emit('turn.started', {}, 'new'); h.emit('input.request', { inputId: 'r' }, 'new');
    assert.equal(h.sent().length, 0);
    h.push.coverFailed(h.store.listEventsOfType(h.thread.id, 'turn.error')[0]); await wait(() => h.sent().length === 1);
    assert.match(h.sent()[0].input, /一轮失败 · Reminder/);
    // The newer turn's question is the push's after all: what the thread waits for was not cleared with the old turn's news.
    h.push.coverFailed(h.store.listEventsOfType(h.thread.id, 'input.request').find(e => e.data.inputId === 'r')!);
    await wait(() => h.sent().length === 2); await wait(async () => (await records(h)).slice(0, 2).every(record => record.result === 'sent'));
    assert.match(h.sent()[1].input, /等你回答 · Reminder/);
    const all = (await records(h));
    assert.deepEqual(all.slice(0, 4).map(({ kind, result, reason }) => [kind, result, reason]), [['question', 'sent', null], ['failure', 'sent', null], ['question', 'dropped', 'covered_by_feishu_chat'], ['failure', 'dropped', 'covered_by_feishu_chat']]);
    assert.equal(new Set(all.map(record => record.key)).size, all.length, 'a record of its own under a key of its own: no two alike in the list');
    assert.match(all[0].key, /:again$/, 'the push that says after the chat is not the record of the push that stood back');
  } finally { await h.close(); }
});

test('a night of urgent pushes is not still the hour\'s count when the held digest goes out at dawn', async () => {
  const h = await setup({ start: night(23, 30) }); try {
    h.push.putSettings({ enabled: true, quietHours: { enabled: true, timeZone: 'UTC' } });
    for (let i = 0; i < 20; i++) h.push.test(); await wait(() => h.sent().length === 20);
    h.manager.notice(h.thread.id, '夜里的一条通知'); await pause();
    assert.equal(h.push.listHeld().count, 1);
    for (let i = 0; i < 10; i++) h.push.test(); await wait(() => h.sent().length === 30);
    // Nine hours on, the hour's allowance is whole again: last night's pushes are not counted against the digest.
    h.advance(night(8, 30, 9) - night(23, 30)); await h.push.settle();
    assert.equal(h.sent().length, 31, 'the digest goes out');
    assert.match(h.sent()[30].input, /^\[LoopX\] 免打扰期间暂存 · 1 条\n/);
    const notice = (await records(h)).find(record => record.kind === 'notice')!;
    assert.deepEqual([notice.result, notice.reason], ['sent', null]);
    assert.equal((await h.push.status()).dropped, 0);
    assert.equal(h.push.listHeld().held[0].released, true, 'released by a digest that went out');
  } finally { await h.close(); }
});

test('held pushes are released only by a digest that was queued: what a limit, or a push switched off, took is dropped and does not wait on', async () => {
  const h = await setup({ start: night(7, 45, 9) }); try {
    h.push.putSettings({ enabled: true, quietHours: { enabled: true, timeZone: 'UTC' } });
    for (let i = 0; i < 20; i++) h.push.test(); await wait(() => h.sent().length === 20);
    h.manager.notice(h.thread.id, '黎明前的一条通知'); await pause();
    assert.deepEqual((({ result, reason }) => [result, reason])((await records(h))[0]), ['queued', 'held_quiet_hours']);
    for (let i = 0; i < 10; i++) h.push.test(); await wait(() => h.sent().length === 30);
    // Dawn: the hour's allowance is spent, and a digest is one routine message.
    h.advance(night(8, 30, 9) - night(7, 45, 9)); await h.push.settle();
    assert.equal(h.sent().length, 30, 'nothing more goes out');
    assert.deepEqual(h.push.listHeld(), { held: [], count: 0 }, 'dropped: it leaves the list instead of waiting on');
    const notice = (await records(h)).find(record => record.kind === 'notice')!;
    assert.deepEqual([notice.result, notice.reason], ['dropped', 'hourly_rate_limit']);
    assert.equal((await h.push.status()).dropped, 1);
    h.advance(MINUTE); await h.push.settle();
    assert.equal((await h.push.status()).dropped, 1, 'counted once');
  } finally { await h.close(); }
  const off = await setup({ start: night(23, 30) }); try {
    off.push.putSettings({ enabled: true, quietHours: { enabled: true, timeZone: 'UTC' } });
    off.manager.notice(off.thread.id, '夜里的一条通知'); await pause();
    assert.equal(off.push.listHeld().count, 1);
    // Switched off before the night is over: at dawn what was held is dropped, not sent once switched on again.
    off.push.putSettings({ enabled: false });
    off.advance(night(8, 30, 9) - night(23, 30)); await off.push.settle();
    assert.deepEqual(off.push.listHeld(), { held: [], count: 0 });
    assert.deepEqual((await records(off)).slice(0, 1).map(({ result, reason }) => [result, reason]), [['dropped', 'push_disabled']]);
    off.push.putSettings({ enabled: true }); off.advance(DAY); await off.push.settle();
    assert.equal(off.sent().length, 0);
  } finally { await off.close(); }
});

for (const cardEnabled of [true, false]) test(`two sends that time out are retried whole, cards ${cardEnabled ? 'on' : 'off'}, not as the bare line`, async () => {
  // The network is down for the first two tries. A timeout is not Feishu refusing the content: the third try is the message itself.
  const h = await setup({ executable: cardCli, timeoutMs: 250 }); try {
    h.push.putSettings({ enabled: true, cardEnabled }); writeFileSync(h.config, JSON.stringify({ sendTimeouts: 2 }));
    h.manager.notice(h.thread.id, 'the whole of it');
    await wait(() => h.sent().length === 3); await wait(async () => (await records(h))[0].result === 'sent');
    assert.deepEqual(h.sent().map(c => c.args[6]), cardEnabled ? ['--content', '--markdown', '--markdown'] : ['--markdown', '--markdown', '--markdown']);
    assert.match(h.sent()[2].input, /来自 agent：the whole of it/, 'the last try carries the text');
    assert.deepEqual([((await records(h))[0].result), (await records(h))[0].reason], ['sent', null]);
    assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1, 'one key for all three');
  } finally { await h.close(); }
});

for (const mode of [{ name: 'cards switched off', settings: { cardEnabled: false }, config: {} }, { name: 'a CLI without cards', settings: {}, config: { cards: false } }]) {
  test(`content Feishu refuses goes out as the bare line with ${mode.name} too`, async () => {
    const h = await setup({ executable: cardCli }); try {
      h.push.putSettings({ enabled: true, ...mode.settings }); writeFileSync(h.config, JSON.stringify({ refuse: 'secret-marker', ...mode.config }));
      h.manager.notice(h.thread.id, 'has secret-marker inside');
      await wait(() => h.sent().length === 2); await wait(async () => (await records(h))[0].result === 'sent');
      assert.deepEqual(h.sent().map(c => c.args[6]), ['--markdown', '--markdown'], 'markdown, then the bare line');
      assert.match(h.sent()[0].input, /来自 agent：has secret-marker inside/);
      assert.equal(h.sent()[1].input, '[LoopX] 通知你\n请打开 LoopX 查看。', 'the last try carries none of the refused text');
      assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1, 'one key for both');
    } finally { await h.close(); }
  });
}

test('two tries the CLI cannot explain are not the network\'s doing: with cards off too, the last try is the bare line', async () => {
  // Refused without a code to say so, twice: the push is not lost over it.
  const h = await setup({ executable: cardCli }); try {
    h.push.putSettings({ enabled: true, cardEnabled: false }); writeFileSync(h.config, JSON.stringify({ refuseQuietly: 'quiet-marker' }));
    h.manager.notice(h.thread.id, 'has quiet-marker inside');
    await wait(() => h.sent().length === 3); await wait(async () => (await records(h))[0].result === 'sent');
    assert.deepEqual(h.sent().map(c => c.args[6]), ['--markdown', '--markdown', '--markdown']);
    assert.match(h.sent()[1].input, /来自 agent：has quiet-marker inside/, 'the second try is still the whole of it');
    assert.equal(h.sent()[2].input, '[LoopX] 通知你\n请打开 LoopX 查看。');
    assert.equal(new Set(h.sent().map(c => c.args.at(-1))).size, 1, 'one key for all three');
  } finally { await h.close(); }
});

test('a thread\'s notices are a minute apart wherever they go: into a digest, or into the held list', async () => {
  const h = await setup({ start: night(22) }); try {
    h.push.putSettings({ enabled: true, quietHours: { enabled: true, timeZone: 'UTC' } });
    h.manager.notice(h.thread.id, '十点的一条'); await wait(() => h.sent().length === 1);
    // Right behind it: the minute of quiet holds, though the second would otherwise wait for a digest.
    h.manager.notice(h.thread.id, '十点紧接着的一条');
    assert.deepEqual((({ result, reason }) => [result, reason])((await records(h))[0]), ['dropped', 'notice_rate_limit']);
    h.advance(night(23, 30) - night(22));
    h.manager.notice(h.thread.id, '夜里的一条'); h.manager.notice(h.thread.id, '夜里紧接着的一条');
    assert.equal(h.push.listHeld().count, 1, 'one is held, not a burst of them');
    const status = await h.push.status();
    assert.deepEqual(status.records.slice(0, 2).map(({ result, reason }) => [result, reason]), [['dropped', 'notice_rate_limit'], ['queued', 'held_quiet_hours']]);
    assert.equal(status.dropped, 2);
  } finally { await h.close(); }
});

test('every push a digest stands for is settled with it, the earliest ones it only counts included', async () => {
  const h = await setup(); try {
    h.push.putSettings({ enabled: true });
    for (let n = 0; n < 10; n++) { h.manager.notice(h.thread.id, `第 ${n} 条`); h.advance(MINUTE); }
    await wait(() => h.sent().length === 1);
    h.advance(10 * MINUTE); await h.push.settle(); await wait(() => h.sent().length === 2);
    assert.match(h.sent()[1].input, /另有 1 条/, 'eight lines, and the ninth counted');
    const status = await h.push.status();
    assert.deepEqual(status.records.map(({ result, reason }) => [result, reason]), Array(10).fill(['sent', null]), 'none of the nine is left queued in the list');
    assert.equal(status.dropped, 0);
  } finally { await h.close(); }
  // The hour's allowance gone by the time the digest is due: all nine are dropped, and all nine are counted.
  const j = await setup(); try {
    j.push.putSettings({ enabled: true });
    for (let i = 0; i < 29; i++) j.push.brief('evening', { title: `晚报 ${i}`, lines: [], text: `第 ${i} 份` }, `flood-${i}`);
    for (let n = 0; n < 10; n++) { j.manager.notice(j.thread.id, `第 ${n} 条`); j.advance(MINUTE); }
    await wait(() => j.sent().length === 30);
    j.advance(10 * MINUTE); await j.push.settle();
    assert.equal(j.sent().length, 30, 'one routine message more than the hour allows');
    assert.equal((await j.push.status()).dropped, 9, 'all nine, the one the lines leave out too');
    const notices = (await records(j)).filter(record => record.kind === 'notice');
    assert.deepEqual(notices.map(({ result, reason }) => [result, reason]), [...Array(9).fill(['dropped', 'hourly_rate_limit']), ['sent', null]], 'the first went out alone; the nine that waited are dropped, none left queued');
  } finally { await j.close(); }
});

test('a save answers with the settings as they are used, and the CLI is asked about cards again once ten minutes have passed on the clock given', async () => {
  const h = await setup({ executable: cardCli, start: night(15, 30) }); try {
    const saved = h.push.putSettings({ enabled: true, recipient: 'test-recipient' });
    assert.deepEqual([saved.coalesceEnabled, saved.cardEnabled, saved.quietHours], [true, true, { enabled: false, start: '23:00', end: '08:30', allowP0: true }]);
    assert.deepEqual(await h.push.getSettings(), saved, 'what a save answers and what a read gives are one');
    // A CLI without cards at first, one with them by and by: the next push is not sent on the old answer.
    writeFileSync(h.config, JSON.stringify({ cards: false }));
    h.push.test(); await wait(() => h.sent().length === 1);
    assert.equal(h.sent()[0].args[6], '--markdown');
    writeFileSync(h.config, '{}');
    h.advance(11 * MINUTE);
    h.push.test(); await wait(() => h.sent().length === 2);
    assert.equal(h.sent()[1].args[6], '--content');
    assert.equal(h.calls().filter(c => c.args[0] === 'help').length, 2, 'asked again, not once for good');
  } finally { await h.close(); }
});

test('a digest too long for one card goes out as a card Feishu takes, cut to fit', async () => {
  const h = await setup({ executable: cardCli, start: night(23, 30) }); try {
    // Fifty held notices, each a line of four-byte characters, and a long address: more together than the 28 KB of a card.
    h.push.putSettings({ enabled: true, baseUrl: `https://example.invalid/${'a'.repeat(1900)}`, quietHours: { enabled: true, timeZone: 'UTC' } });
    for (let i = 0; i < 50; i++) { h.manager.notice(h.thread.id, '😀'.repeat(500)); h.advance(125_000); }
    assert.equal(h.push.listHeld().count, 50);
    h.advance(night(8, 30, 9) - h.at()); await h.push.settle();
    await wait(() => h.sent().length === 1); await wait(async () => (await records(h))[0].result === 'sent');
    assert.equal(h.sent()[0].args[6], '--content');
    assert.ok(Buffer.byteLength(h.sent()[0].args[7]) <= 28 * 1024, 'within what Feishu takes');
    assert.match(cardOf(h.sent()[0]).body.elements[0].content.split('\n').at(-1), /^- 另有 \d+ 条$/, 'what the card leaves out is counted in it');
    assert.ok((await records(h)).every(record => record.result === 'sent'), 'sent, and no failure recorded');
  } finally { await h.close(); }
});

test('PushService validates, persists and sends an explicit profile on every CLI call, and reports app binding', async () => {
  const wrapperDir = mkdtempSync(join(tmpdir(), 'loopx-push-profile-cli-'));
  const executable = join(wrapperDir, 'lark-cli');
  writeFileSync(executable, `#!/usr/bin/env node
import { appendFileSync, readFileSync } from 'node:fs';
const original = process.argv.slice(2);
const input = readFileSync(0, 'utf8');
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify({ args: original, input, credentials: [] }) + '\\n');
const args = original[0] === '--profile' ? original.slice(2) : original;
if (args[0] === 'auth') console.log(JSON.stringify({ appId: 'app_push', identities: { bot: { available: true }, user: { available: true, openId: 'test-recipient' } } }));
else if (args[0] === 'help') console.log('markdown only');
else console.log('{}');
`, { mode: 0o755 });
  const h = await setup({ executable });
  try {
    for (const profile of ['--help', 'a/b', 'two words', 7]) {
      assert.throws(() => h.push.putSettings({ profile }), /invalid profile/);
    }
    h.push.putSettings({ enabled: true, recipient: 'test-recipient', profile: 'managed-push' });
    assert.equal(h.store.hubSetting<any>('push', {}).profile, 'managed-push');
    h.push.test();
    await wait(() => h.calls().some(call => call.args.includes('--markdown') || call.args.includes('--content')));
    assert.ok(h.calls().length >= 3, `auth, help and send all ran: ${JSON.stringify(h.calls())}`);
    for (const call of h.calls()) {
      assert.deepEqual(call.args.slice(0, 2), ['--profile', 'managed-push'], JSON.stringify(call.args));
    }
    const status = await h.push.status();
    assert.equal(status.profile, 'managed-push');
    assert.equal(status.appId, 'app_push');
    assert.equal(status.botReady, true);

    const response = await fetch(h.base + '/api/lark/diagnostics', { headers: { Authorization: 'Bearer test' } });
    assert.equal(response.status, 200);
    const diagnostics = await response.json() as { profiles: Array<{ owner: string; profile: string }>; leases: unknown[]; conflicts: unknown[] };
    assert.equal(diagnostics.profiles.find(profile => profile.owner === 'workbench-push')?.profile, 'managed-push');
    assert.deepEqual(diagnostics.leases, []);
    assert.deepEqual(diagnostics.conflicts, []);
    assert.doesNotMatch(JSON.stringify(diagnostics), /test-recipient|token|secret/i);
  } finally {
    await h.close();
    rmSync(wrapperDir, { recursive: true, force: true });
  }
});

test('owner direct pushes sign markdown, bare text, and card links with a fragment ticket', async () => {
  const secret = 'push-card-signing-secret';
  const h = await setup({ signOwnerUrl: createOwnerCardUrlSigner(secret) });
  try {
    h.push.putSettings({ enabled: true, recipient: 'owner-dm', baseUrl: 'https://example.invalid', coalesceEnabled: false });
    h.emit('turn.started');
    h.emit('approval.request', { approvalId: 'signed-approval', title: 'private command' });
    await wait(() => h.sent().length === 1);
    const call = h.sent()[0];
    assert.equal(call.args[call.args.indexOf('--user-id') + 1], 'owner-dm');
    assert.ok(call.input.includes(`https://example.invalid/#/thread/${h.thread.id}?auth=ct1.`));

    const record = (await h.push.status()).records[0];
    const settings = (h.push as any).view();
    const payload = (h.push as any).payload(record, 'approval', h.thread.id, undefined, undefined, settings, 'now');
    for (const text of [payload.markdown, payload.bare, JSON.stringify(payload.card)]) {
      assert.ok(text.includes('auth=ct1.'), text);
      assert.ok(!text.includes('?auth=ct1.') || text.includes('#/thread/'), 'auth belongs after the fragment route');
    }
    const url = new URL(payload.card.url);
    assert.equal(url.search, '');
    const ticket = new URLSearchParams(url.hash.slice(url.hash.indexOf('?') + 1)).get('auth')!;
    assert.equal(verifyCardLinkTicket(secret, ticket).ok, true);
  } finally {
    await h.close();
  }
});
