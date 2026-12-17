import assert from 'node:assert/strict';
import test from 'node:test';
import { coverage, isSquadReport, lessonResults, pairRuns, teamUsage, type SquadRun } from '../src/loopx/squad-performance.js';

function sample(id: string, learned: boolean, covered = 0): SquadRun {
  return {id,goal:id,version:id,basis:'brief',seconds:10,started:'2026-01-01T00:00:00Z',budget_used:12,
    lead:{total:100,uncached:50},members:[{agent:'edge',role:'Probe',operations:1,accepted:true,
      lesson:learned ? 'method' : null,forwarded:learned ? true : null,
      usage:{total:30,uncached:20},coverage:{basis:'suite',covered,possible:3}}]};
}

test('session, identity and counter shape must match before showing any team metrics', () => {
  const r = sample('one',false);
  const report = {ok:true,name:'qa',session_id:'session',skipped:0,truncated:false,runs:[r]};
  assert.ok(isSquadReport(report,'session','qa'));
  assert.equal(isSquadReport(report,'other','qa'),false);
  assert.equal(isSquadReport(report,'session','another'),false);
  assert.ok(!isSquadReport({...report,runs:[r,r]},'session','qa'));
  assert.deepEqual(coverage(r),{covered:0,possible:3});
  assert.equal(teamUsage(r,'total'),130);
  assert.equal(teamUsage(r,'uncached'),70);
  r.members[0].usage = {total:1,uncached:2};
  assert.ok(!isSquadReport(report,'session','qa'));
  r.members[0].usage = null;
  assert.equal(teamUsage(r,'total'),null);
  r.members[0].operations = 2;
  assert.equal(coverage(r),null);
});

test('a configured method must have been forwarded and compared against exactly one corresponding baseline', () => {
  const r = sample('one', true, 2), base = sample('base',false,1);
  assert.equal(pairRuns([r,base,sample('duplicate-condition',true)]).length,1);
  assert.equal(pairRuns([r,{...base,basis:'other'}]).length,0);
  const stats = lessonResults(pairRuns([r,base]),'uncached');
  assert.equal(stats[0].better,1);
  assert.equal(stats[0].measured,1);
  r.members[0].forwarded = false;
  assert.equal(pairRuns([r,base]).length,0);
  r.members[0].forwarded = true;
  base.members[0].coverage!.basis = 'different checks';
  assert.equal(pairRuns([r,base]).length,0);
  base.members[0].coverage = null;
  assert.equal(pairRuns([r,base]).length,0);
});

test('missing observations do not hide coverage or contribute invented savings', () => {
  const a = sample('a', true,1), b = sample('b',true,0);
  a.members[0].usage = null;
  const stats = lessonResults(pairRuns([a,b,sample('c',false,1),sample('d',false,1)]),'total');
  assert.equal(stats[0].same,1);
  assert.equal(stats[0].worse,1);
  assert.equal(stats[0].measured,1);
});
