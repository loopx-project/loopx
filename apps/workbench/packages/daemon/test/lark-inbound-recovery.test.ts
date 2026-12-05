import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

const A = 'om_fixture_a', B = 'om_fixture_b';
const evidence = process.env.LOOPX_INBOUND_TEST_EVIDENCE;
const cases = ['serial', 'capture', 'effect', 'queue', 'withdraw', 'race', 'restore', 'legacy', 'missing-turn', 'host-interrupted', 'repeat', 'missing-index', 'business-only', 'rewind-hub', 'batch', 'mixed-race', 'before-turn-commit', 'changed-intent', 'restored-proof', 'missing-todo'] as const;

function run(dir: string, phase: string, exitCode = 0): Promise<void> {
  const child = spawn(process.execPath, ['--import', './test/home-env.mjs', '--import', 'tsx', 'test/fixtures/lark-inbound-worker.ts', dir, phase],
    { stdio: ['ignore', 'ignore', 'pipe'] });
  let detail = '';
  child.stderr.on('data', part => { detail = (detail + part).slice(-4000); });
  return new Promise((done, fail) => {
    child.on('error', fail);
    child.on('close', code => code === exitCode ? done() : fail(new Error(`${phase}: ${code}, expected ${exitCode}. ${detail}`)));
  });
}

function feed(dir: string, ...ids: string[]): void {
  writeFileSync(join(dir, 'messages.json'), JSON.stringify({ tasks: [], flags: [], events: [], messages: ids.map(message_id =>
    ({ message_id, sender: { id: 'ou_fixture_owner' }, content: '请确认材料' })) }));
}

function archiveSample(dir: string, sample: string): void {
  mkdirSync(sample, { recursive: true });
  const copy = new DatabaseSync(join(sample, 'receiver.sqlite'));
  try {
    copy.prepare('ATTACH DATABASE ? AS original').run(pathToFileURL(join(dir, 'hub.db')).href + '?mode=ro');
    copy.exec(`CREATE TABLE todos AS SELECT id,text,parent_id,source,owner,proposed FROM original.todos;
      CREATE TABLE todo_proposals AS SELECT id,todo_id,data FROM original.todo_proposals;
      CREATE TABLE events AS SELECT thread_id,seq,turn_id,type,data FROM original.events WHERE type IN ('turn.started','turn.done','turn.error');
      CREATE TABLE signals AS SELECT key,at,payload,disposition FROM original.signals`);
    if (copy.prepare("SELECT name FROM original.sqlite_master WHERE name='router_signal_receipts'").get())
      copy.exec('CREATE TABLE router_signal_receipts AS SELECT * FROM original.router_signal_receipts');
  } finally { copy.close(); }
  const wire = join(dir, 'host.jsonl');
  writeFileSync(join(sample, 'host.jsonl'), existsSync(wire) ? readFileSync(wire) : '');
  writeFileSync(join(sample, 'todo-calls.jsonl'), existsSync(wire + '.actions') ? readFileSync(wire + '.actions') : '');
}

function observe(dir: string, sample?: string) {
  const db = new DatabaseSync(join(dir, 'hub.db'), { readOnly: true });
  try {
    if (sample) archiveSample(dir, sample);
    const todos = db.prepare(`SELECT t.id, json_extract(t.source,'$.ref') AS ref, t.proposed, t.owner,
      json_extract(p.data,'$.state') AS proposalState FROM todos t LEFT JOIN todo_proposals p ON t.id=p.todo_id ORDER BY t.id`).all();
    const turns = db.prepare("SELECT thread_id, turn_id, data FROM events WHERE type='turn.started' ORDER BY rowid").all().flatMap(row => {
      const event = JSON.parse(String(row.data));
      if (event.channel?.kind !== 'lark') return [];
      const refs = String(event.text).split('\n').filter(line => line.startsWith('{"summary":')).map(line => JSON.parse(line).source?.ref);
      return [{ threadId: row.thread_id, turnId: row.turn_id, refs }];
    });
    const host: string[][] = existsSync(join(dir, 'host.jsonl')) ? readFileSync(join(dir, 'host.jsonl'), 'utf8').trim().split('\n').map(l => JSON.parse(l).lines.map((line: string) => JSON.parse(line).source?.ref)) : [];
    const signals = db.prepare('SELECT key, disposition FROM signals ORDER BY key').all().map(row => ({ key:row.key, ...JSON.parse(String(row.disposition)) }));
    const actionFile = join(dir, 'host.jsonl.actions');
    const actions = existsSync(actionFile) ? readFileSync(actionFile, 'utf8').trim().split('\n').map(line => JSON.parse(line)) : [];
    return { todos, turns, host, signals, actions };
  } finally { db.close(); }
}

function restoreInput(dir: string, which: 'restore' | 'missing-turn' | 'missing-index' | 'legacy' | 'business-only' | 'restored-proof' | 'missing-todo'): void {
  const db = new DatabaseSync(join(dir, 'hub.db'));
  try {
    if (which === 'business-only') {
      if (db.prepare("SELECT 1 FROM sqlite_master WHERE name='router_signal_receipts'").get()) db.exec('DELETE FROM router_signal_receipts');
      db.exec("DELETE FROM events WHERE type='turn.started' AND json_extract(data,'$.channel.kind')='lark'");
    }
    if (which === 'missing-todo') db.exec('DELETE FROM todos');
    if (which === 'restored-proof') {
      db.exec("CREATE TABLE original_start AS SELECT * FROM events WHERE type='turn.started' AND json_extract(data,'$.channel.kind')='lark'");
      db.exec("DELETE FROM events WHERE type='turn.started' AND json_extract(data,'$.channel.kind')='lark'");
    }
    if (which === 'restore') db.exec('DELETE FROM signals');
    else if (which === 'missing-turn') db.exec("DELETE FROM events WHERE type='turn.started' AND json_extract(data,'$.channel.kind')='lark'");
    else if (which === 'missing-index' && db.prepare("SELECT name FROM sqlite_master WHERE name='router_signal_receipts'").get()) db.exec('DELETE FROM router_signal_receipts');
    if (which !== 'restore') db.exec(`UPDATE signals SET disposition=json_set(disposition,'$.pending',json('true'))`);
    if (which === 'legacy' && db.prepare("SELECT 1 FROM pragma_table_info('signals') WHERE name='router_intake'").get())
      db.exec('UPDATE signals SET router_intake=NULL');
  } finally { db.close(); }
  rmSync(join(dir,'personal/.loochat/lark-cursors.json'), { force:true });
}

for (const scenario of cases) test('Lark source to Router and Todo: ' + scenario, { timeout: 90000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'inbound-hub-'));
  const snapshots: ReturnType<typeof observe>[] = [];
  const read = (label: string) => observe(dir, evidence ? join(evidence, scenario, label) : undefined);
  try {
    feed(dir, A);
    if (scenario === 'batch') {
      feed(dir,A,A,B,A);
      await run(dir,'normal');
    } else if (scenario === 'rewind-hub') {
      await run(dir, 'initialize');
      copyFileSync(join(dir,'hub.db'), join(dir,'before.db'));
      await run(dir,'normal'); snapshots.push(read('cut'));
      copyFileSync(join(dir,'before.db'), join(dir,'hub.db'));
      rmSync(join(dir,'personal/.loochat/lark-cursors.json'), {force:true});
      await run(dir,'live');
    } else if (scenario === 'race' || scenario === 'mixed-race') {
      if (scenario === 'mixed-race') {
        feed(dir,A,B);
        copyFileSync(join(dir,'messages.json'),join(dir,'mixed.json'));
        feed(dir,A);
      }
      await run(dir, 'initialize');
      // Both workers have read the pending event before either can admit it. Start the
      // second hub after the first is waiting, outside unrelated startup migrations.
      const first = run(dir, 'race-1');
      const ready = async () => {
        const deadline = Date.now() + 30000;
        while (!existsSync(join(dir, 'race-1'))) {
          if (Date.now() >= deadline) throw new Error('first worker did not reach Router delivery');
          await new Promise(resolve => setTimeout(resolve, 25));
        }
      };
      await Promise.race([ready(), first]);
      await Promise.all([first, run(dir, 'race-2')]);
    } else if (scenario === 'legacy') {
      await run(dir, 'capture', 73);
      restoreInput(dir, 'legacy');
    } else if (scenario === 'restore' || scenario === 'missing-turn' || scenario === 'missing-index' || scenario === 'business-only' || scenario === 'restored-proof' || scenario === 'missing-todo') {
      await run(dir, 'normal'); snapshots.push(read('cut'));
      restoreInput(dir, scenario);
    } else if (['capture', 'effect', 'queue', 'host-interrupted', 'before-turn-commit'].includes(scenario)) {
      await run(dir, scenario, 73); snapshots.push(read('cut'));
      if (scenario === 'capture' || scenario === 'queue') feed(dir);
    } else await run(dir, scenario);
    await run(dir, 'recover');
    feed(dir, A);
    await run(dir, 'replay');
    const recovered = read('recovered'); snapshots.push(recovered);
    if (scenario === 'restored-proof') {
      const db = new DatabaseSync(join(dir, 'hub.db'));
      try { db.exec('INSERT INTO events SELECT * FROM original_start'); } finally { db.close(); }
      await run(dir, 'live');
    }
    feed(dir, B);
    await run(dir, 'second');
    const result = read('final');
    if (evidence) {
      mkdirSync(evidence, {recursive:true});
      writeFileSync(join(evidence, scenario + '.json'), JSON.stringify({ scenario, snapshots, result }, null, 2));
    }
    const expectedA = !['withdraw','legacy','host-interrupted','rewind-hub','before-turn-commit','missing-todo'].includes(scenario);
    assert.deepEqual(result.todos.map(r => r.ref).sort(), expectedA ? [A,B] : [B], 'business rows per original source');
    if (scenario === 'repeat' || scenario === 'changed-intent') {
      const calls = result.actions.filter(call => call.ref === A);
      assert.equal(calls.filter(c => c.phase === 'request').length, 2);
      const replies = calls.filter(c => c.phase !== 'request');
      assert.deepEqual(replies.map(c => c.phase), ['response', scenario === 'repeat' ? 'response' : 'rejected']);
      if (scenario === 'repeat') assert.equal(replies[0].id, replies[1].id);
    }
    assert.ok(result.todos.every(row => row.proposed === 1 && row.owner === 'me' && row.proposalState === 'open'));
    assert.deepEqual(result.host.flat().sort(), expectedA || scenario === 'host-interrupted' || scenario === 'rewind-hub' || scenario === 'missing-todo' ? [A,B] : [B], 'calls received by the native fixture');
    assert.deepEqual(result.turns.flatMap(t => t.refs).sort(), ['missing-turn','business-only','rewind-hub'].includes(scenario) ? [B] : result.host.flat().sort(), 'actual Router admissions');
    if (['legacy','missing-turn','business-only','rewind-hub','host-interrupted','before-turn-commit','missing-todo','restored-proof'].includes(scenario))
      assert.equal(recovered.signals.find(row => row.key === 'lark-message:' + A)?.outcome, 'unconfirmed');
    if (scenario === 'restored-proof') assert.equal(result.signals.find(row => row.key === 'lark-message:' + A)?.outcome, 'router');
    if (scenario === 'batch') assert.equal(result.host.length, 1, 'one batch can create two distinct proposals');
    if (scenario === 'business-only') assert.deepEqual(recovered.signals[0].matterIds, [snapshots[0].todos[0].id]);
    if (scenario === 'withdraw') assert.equal(recovered.signals[0]?.outcome, 'withdrawn');
    if (['effect','restore','missing-index','missing-turn'].includes(scenario))
      assert.equal(result.todos.find(t => t.ref === A)?.id, snapshots[0].todos.find(t => t.ref === A)?.id);
  } finally {
    rmSync(dir, { recursive:true, force:true });
  }
});

for (const phase of ['auto-handover', 'handover-restart', 'manual-rebind', 'rebind-during-fork']) {
  test(`Router receipt and proposed matter follow only an authorized handover: ${phase}`, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'loochat-router-transfer-'));
    try {
      feed(dir, A);
      await run(dir, phase, phase === 'handover-restart' ? 73 : 0);
      const { source, target } = JSON.parse(readFileSync(join(dir, 'handover.json'), 'utf8'));
      assert.notEqual(source, target);
      await run(dir, 'recover');
      const first = observe(dir);
      const moved = phase === 'auto-handover' || phase === 'handover-restart';
      assert.deepEqual(first.host.flat(), moved ? [A] : []);
      assert.deepEqual(first.todos.map(todo => todo.ref), moved ? [A] : []);
      assert.deepEqual(first.turns.filter(t => t.refs.includes(A)).map(t => t.threadId), moved ? [target] : []);
      assert.equal(first.signals[0].outcome, moved ? 'router' : 'unconfirmed');
      const db = new DatabaseSync(join(dir, 'hub.db'), { readOnly: true });
      try {
        const row = db.prepare('SELECT thread_id, todo_id FROM router_signal_receipts WHERE signal_key=?').get('lark-message:' + A);
        assert.equal(row?.todo_id, moved ? first.todos[0].id : null);
        if (moved) {
          assert.equal(row?.thread_id, target);
          assert.equal(db.prepare('SELECT agent FROM threads WHERE id=?').get(target)?.agent, 'pi-backup');
        }
        const settings = db.prepare("SELECT value FROM hub_settings WHERE key='personal'").get();
        assert.equal(JSON.parse(String(settings?.value)).model, 'fake/plain', 'handover preserves the configured preference');
      } finally { db.close(); }
      feed(dir, A, B);
      await run(dir, 'live');
      const final = observe(dir);
      assert.deepEqual(final.host.flat().sort(), moved ? [A, B] : [B]);
      if (moved) assert.equal(final.todos.find(todo => todo.ref === A)?.id, first.todos[0].id);
      assert.equal(final.todos.filter(todo => todo.ref === B).length, 1);
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
}

for (const scenario of ['shutdown-before-prompt', 'shutdown-after-proposal', 'legacy-shutdown']) {
  test('Router source survives graceful shutdown: ' + scenario, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'inbound-shutdown-'));
    try {
      feed(dir, A);
      const hasProposal = scenario === 'shutdown-after-proposal';
      await run(dir, hasProposal ? scenario : 'shutdown-before-prompt');
      const stopped = observe(dir);
      assert.deepEqual(stopped.host.flat(), hasProposal ? [A] : []);
      assert.equal(stopped.todos.length, hasProposal ? 1 : 0);
      assert.equal(stopped.turns.length, 1);
      const { threadId, turnId } = stopped.turns[0];
      const db = new DatabaseSync(join(dir, 'hub.db'));
      try {
        assert.equal(db.prepare("SELECT json_extract(data,'$.stopReason') AS reason FROM events WHERE thread_id=? AND turn_id=? AND type='turn.done'")
          .get(threadId, turnId)?.reason, 'cancelled');
        if (scenario === 'legacy-shutdown') {
          // Reopen the same cancelled Turn with the older archive projection and database version.
          db.exec("UPDATE signals SET disposition=json_set(disposition,'$.outcome','router','$.pending',json('false'))");
          db.exec("DELETE FROM hub_settings WHERE key='migration.routerInterruptedDeliveries'");
        } else {
          assert.equal(stopped.signals[0].outcome, hasProposal ? 'router' : 'unconfirmed');
        }
      } finally { db.close(); }
      await run(dir, 'review-after-restart');
      const { listed, checked } = JSON.parse(readFileSync(join(dir, 'review.json'), 'utf8'));
      assert.deepEqual(listed.signals.map((signal: { key: string }) => signal.key), hasProposal ? [] : ['lark-message:' + A]);
      assert.equal(checked.disposition.outcome, hasProposal ? 'router' : 'unconfirmed');
      if (!hasProposal) assert.equal(checked.disposition.reason, 'router-turn-interrupted');
      await run(dir, 'live');
      const replay = observe(dir);
      assert.deepEqual(replay.host, stopped.host);
      assert.deepEqual(replay.todos, stopped.todos);
      assert.deepEqual(replay.turns, stopped.turns);
      assert.equal(replay.signals[0].outcome, checked.disposition.outcome);
      if (evidence) {
        mkdirSync(evidence, { recursive: true });
        writeFileSync(join(evidence, scenario + '.json'), JSON.stringify({ stopped, listed, checked, replay }, null, 2));
      }
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
}
