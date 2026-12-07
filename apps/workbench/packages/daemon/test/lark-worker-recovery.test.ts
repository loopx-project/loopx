import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import test, { type TestContext } from 'node:test';

const a = 'om_fixture_a', b = 'om_fixture_b';
const workerOne = '11111111-1111-4111-8111-111111111111';
function fixture(t: TestContext) {
  const root = mkdtempSync(join(tmpdir(), 'workbench-worker-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const dbPath = join(root, 'hub.db');
  function messages(...ids: string[]) {
    writeFileSync(join(root, 'messages.json'), JSON.stringify({ tasks: [], flags: [], events: [], messages: ids.map(message_id => ({
      message_id, thread_id: 'omt_fixture', sender: { id: 'ou_fixture' }, content: '请核对材料',
    })) }));
  }
  function run(phase: string, expected = 0) {
    const result = spawnSync(process.execPath, ['--import', 'tsx', resolve('test/fixtures/lark-worker-hub.ts'), root, phase],
      { encoding: 'utf8', timeout: 45_000, env: { ...process.env, HOME: root } });
    assert.equal(result.status, expected, String(result.error ?? result.stderr));
  }
  function calls() {
    const file = join(root, 'worker-wire.jsonl');
    if (!existsSync(file)) return [];
    return readFileSync(file, 'utf8').trim().split('\n').map(line => JSON.parse(line) as {
      worker: string; matter: string | null; lines: string[];
    });
  }
  function receipts() {
    return calls().filter(call => call.matter).flatMap(call => call.lines.map(line =>
      [call.worker, call.matter, JSON.parse(line).source.ref].join('/'))).sort();
  }
  function db<T>(read: (db: DatabaseSync) => T) {
    const db = new DatabaseSync(dbPath);
    try { return read(db); } finally { db.close(); }
  }
  function outcome(id: string) {
    return db(db => db.prepare("SELECT json_extract(disposition,'$.outcome') AS outcome FROM signals WHERE key = ?")
      .get('lark-message:' + id)?.outcome);
  }
  messages(a);
  return { root, dbPath, messages, run, db, calls, receipts, outcome };
}

test('a completed native Worker turn settles the original matter across three reoffers and a newer linked Worker', t => {
  const h = fixture(t);
  h.run('cut', 73);
  h.run('relink');
  h.run('replay');
  h.messages(a, b);
  h.run('normal');
  assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a, 'worker-two/matter-one/' + b]);
  assert.equal(h.outcome(a), 'delivered');
  assert.equal(h.outcome(b), 'delivered');
  const turns = h.db(db => db.prepare("SELECT COUNT(*) AS n FROM events WHERE thread_id = ? AND type = 'turn.started'").get(workerOne));
  assert.equal(turns?.n, 1);
});

test('same source completes each subscribed matter once across a mid-fanout crash', t => {
  const h = fixture(t);
  h.run('fanout-cut', 73);
  h.run('replay');
  assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a, 'worker-two/matter-two/' + a]);
});

test('restoring the hub before intake holds A without any new host calls and still admits identical B', t => {
  const h = fixture(t);
  h.run('prepare');
  const before = join(h.root, 'before.db');
  copyFileSync(h.dbPath, before);
  h.run('cut', 73);
  const received = h.calls();
  h.db(db => db.exec('PRAGMA wal_checkpoint(TRUNCATE)'));
  const after = join(h.root, 'after.db');
  copyFileSync(h.dbPath, after);
  copyFileSync(before, h.dbPath);
  assert.equal(h.db(db => db.prepare("SELECT count(*) AS n FROM events WHERE type = 'turn.started'").get()?.n), 0);
  h.run('replay');
  assert.deepEqual(h.calls(), received, 'neither the Worker nor the Router received another prompt');
  assert.equal(h.outcome(a), 'unconfirmed');
  const key = 'lark-message:' + a;
  const unresolved = h.db(db => JSON.parse(String(db.prepare('SELECT disposition FROM signals WHERE key = ?').get(key)?.disposition)));
  h.db(db => {
    db.prepare('ATTACH DATABASE ? AS recovered').run(after);
    db.prepare('INSERT INTO events SELECT * FROM recovered.events WHERE thread_id = ?').run(workerOne);
  });
  h.run('replay');
  assert.deepEqual(h.calls(), received, 'returning evidence is reconciled without another host call');
  assert.equal(h.outcome(a), 'delivered');
  // The same restored Worker evidence cannot clear an independent missing Router receipt.
  h.db(db => db.prepare('UPDATE signals SET disposition = ?, router_intake = NULL WHERE key = ?')
    .run(JSON.stringify({ ...unresolved, reason: 'router-receipt-missing' }), key));
  h.run('replay');
  const mixed = h.db(db => JSON.parse(String(db.prepare('SELECT disposition FROM signals WHERE key = ?').get(key)?.disposition)));
  assert.equal(mixed.outcome, 'unconfirmed');
  assert.equal(mixed.reason, 'router-receipt-missing');
  assert.deepEqual(mixed.deliveries, [{ matterId: 'matter-one', threadId: workerOne }]);
  assert.deepEqual(h.calls(), received);
  h.messages(a, b);
  h.run('normal');
  assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a, 'worker-one/matter-one/' + b]);
  assert.equal(h.outcome(b), 'delivered');
});

test('a queued Worker delivery is recovered with its original identity; manual withdrawal is final', t => {
  for (const phase of ['queue-cut', 'withdraw']) {
    const h = fixture(t);
    h.run(phase, phase === 'queue-cut' ? 74 : 0);
    h.run('replay');
    assert.deepEqual(h.receipts(), phase === 'queue-cut' ? ['worker-one/matter-one/' + a] : []);
    assert.equal(h.outcome(a), phase === 'queue-cut' ? 'delivered' : 'withdrawn');
  }
});

test('a queued Worker completes its original turn while an interrupted Router notice stays unconfirmed', t => {
  const h = fixture(t);
  const key = 'lark-message:' + a;
  h.run('queue-cut-with-router-running', 74);
  assert.deepEqual(h.receipts(), []);
  const before = h.calls();
  assert.equal(before.filter(call => !call.matter && call.lines.some(line => JSON.parse(line).delivered)).length, 1);
  const queued = h.db(db => {
    db.prepare('ATTACH DATABASE ? AS worker').run(join(h.root, 'lark-worker-receipts.db'));
    return db.prepare("SELECT turn_id FROM worker.receipts WHERE signal_key=? AND thread_id=? AND state='queued'").get(key, workerOne);
  });
  assert.ok(queued);
  h.run('replay');
  assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a]);
  assert.equal(h.calls().length, before.length + 1, 'only the originally queued Worker receives a prompt after restart');
  h.db(db => {
    assert.ok(db.prepare("SELECT 1 FROM events WHERE thread_id=? AND turn_id=? AND type='turn.done' AND json_extract(data,'$.stopReason')='end_turn'")
      .get(workerOne, queued.turn_id));
    const row = db.prepare('SELECT disposition FROM signals WHERE key=?').get(key)!;
    const disposition = JSON.parse(String(row.disposition));
    assert.deepEqual(disposition.deliveries, [{ matterId: 'matter-one', threadId: workerOne }]);
    assert.equal(disposition.outcome, 'unconfirmed');
    assert.equal(disposition.reason, 'router-turn-interrupted');
  });
});

test('an interrupted attempt without a confirmed outcome never restarts on replay', t => {
  for (const [phase, code, effects] of [['intent-cut', 75, 0], ['inflight-cut', 73, 1]] as const) {
    const h = fixture(t);
    h.run(phase, code);
    const atCut = h.calls();
    assert.equal(h.receipts().length, effects);
    h.run('replay');
    assert.deepEqual(h.calls(), atCut);
    assert.equal(h.outcome(a), 'unconfirmed');
    h.messages(a, b);
    h.run('normal');
    assert.equal(h.receipts().filter(call => call.endsWith('/' + b)).length, 1);
    assert.equal(h.outcome(a), 'unconfirmed');
  }
});

for (const original of ['queue-cut', 'normal'] as const) {
  test(`a surviving seen cursor recovers only the original Worker receipt after ${original}`, t => {
    const h = fixture(t);
    h.run('prepare');
    const before = join(h.root, 'before-intake.db');
    copyFileSync(h.dbPath, before);
    h.run(original, original === 'queue-cut' ? 74 : 0);
    const atCut = h.calls();
    const source = 'lark-message:' + a;
    const cursor = JSON.parse(readFileSync(join(h.root, 'personal', '.loopx-workbench', 'lark-cursors.json'), 'utf8'));
    assert.ok(cursor.seen.includes(source));
    const archived = h.db(db => db.prepare('SELECT * FROM signals WHERE key = ?').get(source)!);
    h.db(db => db.exec('PRAGMA wal_checkpoint(TRUNCATE)'));
    copyFileSync(before, h.dbPath);
    if (original === 'normal') {
      // An earlier collector may already have materialized the cursor-only archive row.
      h.db(db => db.prepare('INSERT INTO signals (key, at, payload, disposition, updated_at) VALUES (?, ?, ?, ?, ?)').run(
        source, archived.at, archived.payload, JSON.stringify({ outcome: 'router', reason: 'legacy-seen' }), archived.updated_at));
    }
    h.run('new-subscription');
    h.run('replay');
    assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a]);
    const disposition = h.db(db => JSON.parse(String(db.prepare('SELECT disposition FROM signals WHERE key = ?').get(source)?.disposition)));
    assert.deepEqual(disposition.matterIds, ['matter-one']);
    assert.equal(disposition.pending, false);
    if (original === 'queue-cut') {
      assert.equal(disposition.outcome, 'delivered');
      assert.equal(h.calls().length, atCut.length + 1, 'only the original queued Worker starts');
    } else {
      assert.equal(disposition.outcome, 'unconfirmed');
      assert.deepEqual(h.calls(), atCut, 'an uncertain delivery does not wake either host');
    }
    h.messages(a, b);
    h.run('normal');
    assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a, 'worker-one/matter-one/' + b, 'worker-two/matter-two/' + b]);
  });
}

for (const phase of ['new-subscription', 'new-association']) {
  test(`ordinary pending replay keeps its original targets after ${phase}`, t => {
    const h = fixture(t);
    h.run('cut', 73);
    h.run(phase);
    h.run('replay');
    assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a]);
    h.messages(a, b);
    h.run('normal');
    assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a, 'worker-one/matter-one/' + b, 'worker-two/matter-two/' + b]);
  });
}

test('an archived delivered signal projects an interrupted original Worker turn as unconfirmed after restart', t => {
  const h = fixture(t);
  const key = 'lark-message:' + a;
  h.run('delivered-exit', 76);
  const atCut = h.calls();
  assert.deepEqual(h.receipts(), ['worker-one/matter-one/' + a]);
  assert.equal(h.outcome(a), 'delivered');

  h.run('replay');
  assert.deepEqual(h.calls(), atCut, 'reconciling an interrupted Worker does not re-dispatch Worker or Router');
  const interrupted = h.db(db => {
    const row = db.prepare('SELECT disposition FROM signals WHERE key = ?').get(key)!;
    const error = db.prepare("SELECT 1 FROM events WHERE thread_id = ? AND type = 'turn.error' AND json_extract(data, '$.code') = 'interrupted'").get(workerOne);
    return { disposition: JSON.parse(String(row.disposition)), error: Boolean(error) };
  });
  assert.equal(interrupted.error, true);
  assert.equal(interrupted.disposition.outcome, 'unconfirmed');
  assert.equal(interrupted.disposition.deliveries, undefined);
  assert.deepEqual(interrupted.disposition.workerStates, [{ matterId: 'matter-one', threadId: workerOne, state: 'unconfirmed' }]);

  // Control: normal Worker completion preserves delivered outcome on replay with zero unconfirmed items.
  const ctrl = fixture(t);
  ctrl.run('normal');
  const ctrlCalls = ctrl.calls();
  ctrl.run('replay');
  assert.deepEqual(ctrl.calls(), ctrlCalls);
  assert.equal(ctrl.outcome(a), 'delivered');
});
