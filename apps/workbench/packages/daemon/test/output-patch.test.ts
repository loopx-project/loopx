import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { HistoryEvent } from '../src/history.js';
import { outputPatch, outputPatches, type OutputPatch } from '../src/output-patch.js';

const apply = (last: string, p: OutputPatch) => last.slice(0, p.head) + p.middle + last.slice(p.tail) + p.end;
const event = (seq: number, type: string, data: Record<string, unknown>, turnId = 'turn'): HistoryEvent =>
  ({ threadId: 'th', turnId, seq, type, ts: '', data });

test('a patch always gives back the next output, whatever changed', () => {
  // A fixed generator: the same texts on every run.
  let seed = 7;
  const random = (n: number) => (seed = (seed * 48271) % 2147483647) % n;
  const text = (n: number) => Array.from({ length: n }, () => ['a', 'b', '\n', '错', '\ud83d', '\ude00'][random(6)]).join('');
  for (let i = 0; i < 3000; i++) {
    const last = text(random(200));
    const cut = random(last.length + 1);
    const next = [last + text(random(20)), last.slice(cut) + text(random(20)), text(random(200)),
      last.slice(0, cut) + text(random(9)) + last.slice(Math.min(last.length, cut + random(40))) + text(random(20)), ''][random(5)];
    // Over the wire and back, so a character cut in half has to survive JSON too.
    const patch = JSON.parse(JSON.stringify(outputPatch(last, next))) as OutputPatch;
    assert.equal(apply(last, patch), next);
  }
});

test('growing output sends each part once, also past the storage cap', () => {
  const send = outputPatches();
  const line = (i: number) => `${i} ok - a test that passed\n`;
  // What the store makes of an output over its cap: the start, a count, and the newest end.
  const capped = (s: string) => s.length <= 4000 ? s : `${s.slice(0, 3000)}\n[truncated, ${s.length - 4000} chars omitted]\n${s.slice(-1000)}`;
  let full = '';
  let shown = '';
  let sent = 0;
  for (let i = 0; i < 1000; i++) {
    full += line(i);
    const out = send(event(i, 'tool.update', { id: 'call', status: 'in_progress', output: capped(full) }));
    sent += JSON.stringify(out).length;
    shown = out.data.outputPatch ? apply(shown, out.data.outputPatch as OutputPatch) : String(out.data.output);
    assert.equal(shown, capped(full));
    assert.equal(out.data.status, 'in_progress');
  }
  assert.ok(sent < full.length * 10, `sent ${sent} for ${full.length}`);
});

test('calls and turns do not share text, and a finished call is forgotten', () => {
  const send = outputPatches();
  const whole = (ev: HistoryEvent) => assert.equal(send(ev), ev);
  whole(event(1, 'tool.update', { id: 'a', output: 'one' }));
  whole(event(2, 'tool.update', { id: 'b', output: 'one two' }));
  whole(event(3, 'tool.update', { id: 'a', output: 'one two' }, 'other'));
  whole(event(4, 'tool.update', { id: 'a', status: 'in_progress' }));
  whole(event(5, 'message.delta', { text: 'one' }));
  const end = event(6, 'tool.end', { id: 'a', output: 'one two', status: 'completed' });
  assert.deepEqual(send(end).data, { id: 'a', status: 'completed', outputPatch: { head: 3, middle: '', tail: 3, end: ' two' } });
  assert.equal(end.data.output, 'one two', 'the event itself goes to other listeners untouched');
  whole(event(7, 'tool.update', { id: 'a', output: 'one two three' }));
});
