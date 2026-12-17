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

test('runs without confirmed lead settings stay visible but cannot pair even with each other', () => {
  const runs = [sample('on',true), sample('off',false)].map(r => ({...r, basis:null}));
  const report = {ok:true,name:'qa',session_id:'session',skipped:0,truncated:false,runs};
  assert.ok(isSquadReport(report,'session','qa'));
  assert.deepEqual(pairRuns(runs),[]);
  assert.deepEqual(pairRuns([runs[0],sample('other',false)]),[]);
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

test('lesson recommendations require distinct task evidence, not repeated launches or token savings', () => {
  const assess = (values: number[], repeated = false) => {
    const runs = values.flatMap((value,i) => {
      const basis = 'task-' + i;
      const task = repeated ? 'single' : basis;
      return [{...sample('on-'+i,true,value),basis,task}, {...sample('base-'+i,false,1),basis,task}];
    });
    return lessonResults(pairRuns(runs),'uncached')[0].advice;
  };
  assert.equal(assess([2,2]),'insufficient');
  assert.equal(assess([2,2,2],true),'insufficient');
  assert.equal(assess([2,1,2]),'keep');
  assert.equal(assess([1,1,1]),'watch');
  assert.equal(assess([0,0,1]),'retire');
  assert.equal(assess([0,2,2]),'watch');
  assert.equal(assess([0,2,0]),'watch');
});

test('repeated runs of the same task cannot outvote two ties', () => {
  const runs = [2,2,1,1].flatMap((value,i) => {
    const basis = i < 2 ? 'repeat' : 'distinct-'+i, task = basis;
    return [{...sample('on-'+i,true,value),basis,task}, {...sample('base-'+i,false,1),basis,task}];
  });
  const [result] = lessonResults(pairRuns(runs),'total');
  assert.equal(result.distinct,3);
  assert.equal(result.advice,'watch');
});
