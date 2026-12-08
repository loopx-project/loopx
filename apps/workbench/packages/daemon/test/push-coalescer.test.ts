import test from 'node:test';
import assert from 'node:assert/strict';
import { DEFAULT_QUIET_HOURS, KeyedCoalescer, isClock, isQuietAt, isTimeZone, quietEndsAt, tierOf, type QuietHours } from '../src/push-coalescer.js';

const at = (hour: number, minute = 0, day = 8) => Date.UTC(2026, 11, day, hour, minute);
const night: QuietHours = { enabled: true, start: '23:00', end: '08:30', timeZone: 'UTC' };
const entry = (n: number, time: number) => ({ at: time, summary: `item ${n}`, value: n });

test('a push is urgent or routine, and every kind is one of the two', () => {
  for (const kind of ['approval', 'question', 'plan', 'confirmation', 'failure', 'snooze', 'test'] as const) assert.equal(tierOf(kind), 'p0', kind);
  for (const kind of ['notice', 'scheduled', 'morning', 'evening'] as const) assert.equal(tierOf(kind), 'p1', kind);
});

test('a clock is exactly HH:mm, zero-padded, inside one day', () => {
  for (const value of ['00:00', '08:30', '23:59']) assert.ok(isClock(value), value);
  for (const value of ['24:00', '8:30', '08:60', '0830', '08:3', ' 08:30', '08:30 ', '12:00:00', 830, null, undefined]) assert.ok(!isClock(value), String(value));
  assert.deepEqual(DEFAULT_QUIET_HOURS, { enabled: false, start: '23:00', end: '08:30', allowP0: true });
});

test('a night that crosses midnight is quiet from its start up to, not including, its end', () => {
  for (const [time, quiet] of [[at(12), false], [at(22, 59) + 59_000, false], [at(23), true], [at(23, 0, 8) + 1, true], [at(3), true], [at(8, 29) + 59_000, true], [at(8, 30), false], [at(8, 31), false]] as const) {
    assert.equal(isQuietAt(time, night), quiet, new Date(time).toISOString());
  }
});

test('a window inside one day, and one that is off or empty, read the same way', () => {
  const nap: QuietHours = { enabled: true, start: '13:00', end: '14:00', timeZone: 'UTC' };
  assert.equal(isQuietAt(at(12, 59) + 59_000, nap), false); assert.equal(isQuietAt(at(13), nap), true);
  assert.equal(isQuietAt(at(13, 59) + 59_000, nap), true); assert.equal(isQuietAt(at(14), nap), false);
  assert.equal(isQuietAt(at(13, 30), { ...nap, enabled: false }), false);
  assert.equal(isQuietAt(at(13, 30), { ...nap, start: '13:00', end: '13:00' }), false);
  assert.equal(isQuietAt(Number.NaN, nap), false);
});

test('times are read in the zone given, or the daemon\'s own; a zone nobody knows falls back to the daemon\'s', () => {
  assert.ok(isTimeZone('Asia/Shanghai')); assert.ok(!isTimeZone('Mars/Olympus')); assert.ok(!isTimeZone(''));
  const shanghai: QuietHours = { enabled: true, start: '09:00', end: '10:00', timeZone: 'Asia/Shanghai' };
  assert.equal(isQuietAt(Date.UTC(2026, 11, 8, 1, 30), shanghai), true, '09:30 in Shanghai');
  assert.equal(isQuietAt(Date.UTC(2026, 11, 8, 2), shanghai), false, '10:00 in Shanghai');
  const halfPastEleven = new Date(2026, 11, 8, 23, 30).getTime();
  assert.equal(isQuietAt(halfPastEleven, { ...night, timeZone: undefined }), true, 'the daemon\'s zone');
  assert.equal(isQuietAt(halfPastEleven, { ...night, timeZone: 'Mars/Olympus' }), true, 'an unknown zone is not a failure');
});

test('the end of quiet time is the minute it ends, to the minute, wherever the night started', () => {
  assert.equal(quietEndsAt(at(12), night), null);
  assert.equal(quietEndsAt(at(23, 0, 8) + 1, night), at(8, 30, 9));
  assert.equal(quietEndsAt(at(23, 30) + 20_000, night), at(8, 30, 9), 'seconds do not push the end into the next minute');
  assert.equal(quietEndsAt(at(0, 10, 9), night), at(8, 30, 9));
  assert.equal(quietEndsAt(at(8, 29, 9) + 59_000, night), at(8, 30, 9));
  assert.equal(quietEndsAt(at(8, 30, 9), night), null);
  assert.equal(quietEndsAt(at(13, 30), { enabled: true, start: '13:00', end: '14:00', timeZone: 'UTC' }), at(14));
  assert.equal(quietEndsAt(at(23, 30), { ...night, timeZone: 'Asia/Shanghai' }), at(0, 30, 9), '07:30 in Shanghai ends at 08:30 there, which is 00:30 UTC');
});

test('the end of quiet time is the first minute that is not quiet: inside a short night, a long one, and one the clocks turn back in', () => {
  // In New York on 1 November 2026 the clocks turn back at two. The quarter hour before that is day; 01:00 to 01:45 is night a second time.
  const twice: QuietHours = { enabled: true, start: '00:45', end: '01:45', timeZone: 'America/New_York' };
  const oneOClock = Date.UTC(2026, 10, 1, 5), quarterToTwo = Date.UTC(2026, 10, 1, 5, 45);
  assert.equal(isQuietAt(oneOClock, twice), true); assert.equal(isQuietAt(quarterToTwo, twice), false);
  assert.equal(isQuietAt(Date.UTC(2026, 10, 1, 6), twice), true, 'the clock reads one again an hour later');
  assert.equal(quietEndsAt(oneOClock, twice), quarterToTwo, 'the night around now ends where the day begins, not an hour later');
  assert.equal(quietEndsAt(quarterToTwo, twice), null);
  // A night of twenty minutes ends at its end, wherever inside it the question is asked.
  const nap: QuietHours = { enabled: true, start: '13:00', end: '13:20', timeZone: 'UTC' };
  assert.equal(quietEndsAt(at(13), nap), at(13, 20)); assert.equal(quietEndsAt(at(13, 19) + 59_000, nap), at(13, 20));
  // All but a minute of the day: the end is a day off at most, and it is the right one.
  const allButOne: QuietHours = { enabled: true, start: '08:30', end: '08:29', timeZone: 'UTC' };
  assert.equal(quietEndsAt(at(8, 30) + 30_000, allButOne), at(8, 29, 9));
  assert.equal(quietEndsAt(at(12), allButOne), at(8, 29, 9));
});

test('the first push goes out; the rest inside the merge span wait for one digest', () => {
  const coalescer = new KeyedCoalescer<number>();
  assert.deepEqual(coalescer.offer('scheduled', entry(1, 0), 0), { action: 'send', flushes: [] });
  assert.deepEqual(coalescer.offer('scheduled', entry(2, 60_000), 60_000), { action: 'merge', flushes: [] });
  assert.deepEqual(coalescer.offer('scheduled', entry(3, 120_000), 120_000), { action: 'merge', flushes: [] });
  assert.equal(coalescer.waiting(), 2);
  assert.equal(coalescer.nextDue(120_000), 600_000, 'ten minutes after the message that went out');
  assert.deepEqual(coalescer.due(599_999), []);
  assert.deepEqual(coalescer.due(600_000), [{ key: 'scheduled', entries: [entry(2, 60_000), entry(3, 120_000)], leftOut: [], total: 2, reason: 'merge_gap' }]);
  assert.equal(coalescer.waiting(), 0);
  assert.equal(coalescer.nextDue(600_000), 1_800_000, 'nothing waits; the window closes half an hour after it opened');
});

test('a digest keeps the newest eight and still counts the rest', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('scheduled', entry(1, 0), 0);
  for (let n = 2; n <= 13; n++) assert.equal(coalescer.offer('scheduled', entry(n, n * 1000), n * 1000).action, 'merge');
  const [digest] = coalescer.due(600_000);
  assert.equal(digest.total, 12); assert.equal(digest.reason, 'merge_gap');
  assert.deepEqual(digest.entries.map(item => item.value), [6, 7, 8, 9, 10, 11, 12, 13], 'oldest first, the earliest four left out');
  assert.deepEqual(digest.leftOut.map(item => item.value), [2, 3, 4, 5], 'left out of the lines, and still handed over with the digest that stands for them');
  assert.equal(digest.entries.length + digest.leftOut.length, digest.total);
});

test('after a quiet merge span the next push is a first again and goes out at once', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:a', entry(1, 0), 0);
  coalescer.offer('thread:a', entry(2, 60_000), 60_000);
  assert.deepEqual(coalescer.offer('thread:a', entry(3, 700_000), 700_000), { action: 'send', flushes: [
    { key: 'thread:a', entries: [entry(2, 60_000)], leftOut: [], total: 1, reason: 'merge_gap' },
  ] });
  assert.equal(coalescer.nextDue(700_000), 700_000 + 1_800_000, 'a new window');
});

test('a window closes half an hour after it opened, with what it still holds', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:a', entry(1, 0), 0);
  coalescer.offer('thread:a', entry(2, 5_000), 5_000);
  // Asked eighteen minutes late, the digest still goes out once, and the window counts from then.
  assert.deepEqual(coalescer.due(1_250_000), [{ key: 'thread:a', entries: [entry(2, 5_000)], leftOut: [], total: 1, reason: 'merge_gap' }]);
  assert.deepEqual(coalescer.offer('thread:a', entry(3, 1_250_001), 1_250_001), { action: 'merge', flushes: [] });
  assert.equal(coalescer.nextDue(1_250_001), 1_800_000, 'the window closes before this merge span would end');
  assert.deepEqual(coalescer.due(1_800_000), [{ key: 'thread:a', entries: [entry(3, 1_250_001)], leftOut: [], total: 1, reason: 'window_end' }]);
  assert.deepEqual(coalescer.due(9_000_000), []);
  assert.equal(coalescer.nextDue(9_000_000), null);
  assert.deepEqual(coalescer.offer('thread:a', entry(4, 9_000_002), 9_000_002), { action: 'send', flushes: [] });
});

test('a window nobody asked about in time hands everything out once, whenever the next look is', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:a', entry(1, 0), 0);
  coalescer.offer('thread:a', entry(2, 5_000), 5_000);
  assert.deepEqual(coalescer.due(9_000_000), [{ key: 'thread:a', entries: [entry(2, 5_000)], leftOut: [], total: 1, reason: 'merge_gap' }]);
  assert.deepEqual(coalescer.due(9_000_001), []);
  assert.deepEqual(coalescer.offer('thread:a', entry(3, 9_000_002), 9_000_002), { action: 'send', flushes: [] });
});

test('keys are separate windows, and the earliest digest comes first', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:b', entry(1, 0), 0); coalescer.offer('thread:a', entry(2, 300_000), 300_000);
  coalescer.offer('thread:b', entry(3, 400_000), 400_000); coalescer.offer('thread:a', entry(4, 500_000), 500_000);
  assert.equal(coalescer.waiting(), 2);
  assert.deepEqual(coalescer.due(1_000_000).map(flush => [flush.key, flush.entries.map(item => item.value)]), [['thread:b', [3]], ['thread:a', [4]]]);
});

test('switching coalescing off hands out everything that waits', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:a', entry(1, 0), 0); coalescer.offer('thread:a', entry(2, 1), 1); coalescer.offer('thread:b', entry(3, 2), 2);
  const all = coalescer.takeAll();
  assert.deepEqual(all.map(flush => [flush.key, flush.total, flush.reason]), [['thread:a', 1, 'window_end']]);
  assert.equal(coalescer.waiting(), 0); assert.equal(coalescer.nextDue(3), null);
  assert.deepEqual(coalescer.offer('thread:a', entry(4, 4), 4), { action: 'send', flushes: [] });
});

test('a full coalescer forgets an idle window first, never one that waits', () => {
  const coalescer = new KeyedCoalescer<number>({ maxKeys: 2 });
  coalescer.offer('thread:a', entry(1, 0), 0); coalescer.offer('thread:b', entry(2, 0), 0);
  coalescer.offer('thread:b', entry(3, 1), 1);
  assert.equal(coalescer.offer('thread:c', entry(4, 2), 2).action, 'send', 'thread:a made room');
  assert.deepEqual(coalescer.offer('thread:a', entry(5, 3), 3), { action: 'send', flushes: [] }, 'thread:a starts over while thread:b keeps its waiting push');
  assert.deepEqual(coalescer.takeAll().map(flush => [flush.key, flush.entries.map(item => item.value)]), [['thread:b', [3]]]);
});

test('a full coalescer where every window waits ends the oldest at once, and its digest goes with the rest', () => {
  const coalescer = new KeyedCoalescer<number>({ maxKeys: 2 });
  coalescer.offer('thread:a', entry(1, 0), 0); coalescer.offer('thread:a', entry(2, 100), 100);
  coalescer.offer('thread:b', entry(3, 200), 200); coalescer.offer('thread:b', entry(4, 300), 300);
  // No window to forget: the one opened first ends now, ten minutes before its digest was due.
  assert.deepEqual(coalescer.offer('thread:c', entry(5, 400), 400), { action: 'send', flushes: [
    { key: 'thread:a', entries: [entry(2, 100)], leftOut: [], total: 1, reason: 'window_end' },
  ] });
  assert.equal(coalescer.waiting(), 1, 'only thread:b still waits');
  // thread:c is idle by then: it makes room for thread:a, which starts over.
  assert.deepEqual(coalescer.offer('thread:a', entry(6, 500), 500), { action: 'send', flushes: [] });
  assert.deepEqual(coalescer.takeAll().map(flush => [flush.key, flush.entries.map(item => item.value)]), [['thread:b', [4]]]);
});

test('a digest\'s moment is still the next one after it has passed, until the digest is handed out', () => {
  const coalescer = new KeyedCoalescer<number>();
  coalescer.offer('thread:a', entry(1, 0), 0);
  coalescer.offer('thread:a', entry(2, 60_000), 60_000);
  assert.equal(coalescer.nextDue(599_999), 600_000);
  assert.equal(coalescer.nextDue(600_000), 600_000, 'due this very moment');
  assert.equal(coalescer.nextDue(650_000), 600_000, 'asked late, the moment itself is still the answer');
  assert.equal(coalescer.nextDue(1_800_000), 600_000, 'past the close of the window as well: what waits is not left behind');
  assert.equal(coalescer.nextDue(9_000_000), 600_000);
  assert.deepEqual(coalescer.due(9_000_000), [{ key: 'thread:a', entries: [entry(2, 60_000)], leftOut: [], total: 1, reason: 'merge_gap' }]);
  assert.equal(coalescer.nextDue(9_000_000), null, 'nothing waits any more and the window is gone');
});
