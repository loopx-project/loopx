import assert from 'node:assert/strict';
import test from 'node:test';
import { isSquadReport, type SquadRun } from '../src/loopx/squad-performance.js';

import { projectSquadReport } from '../../../../../loopx/control_plane/collaboration/squad_performance.ts';

function sample(id: string, learned: boolean, covered = 0): SquadRun {
  return {id,goal:id,version:id,basis:'brief',seconds:10,started:'2026-01-01T00:00:00Z',budget_used:12,
    lead:{total:100,uncached:50},members:[{agent:'edge',role:'Probe',operations:1,accepted:true,
      lesson:learned ? 'method' : null,forwarded:learned ? true : null,
      usage:{total:30,uncached:20},coverage:{basis:'suite',covered,possible:3}}]};
}

test('session, identity and counter shape must match before showing any team metrics', () => {
  const r = sample('one',false);
  const raw = {ok:true,name:'qa',session_id:'session',skipped:0,truncated:false,runs:[r]};
  assert.ok(!isSquadReport(raw,'session','qa'));
  const report = {...raw, ...projectSquadReport(raw)};
  assert.ok(isSquadReport(report,'session','qa'));
  assert.equal(isSquadReport(report,'other','qa'),false);
  assert.equal(isSquadReport(report,'session','another'),false);
  assert.ok(!isSquadReport({...report,runs:[r,r]},'session','qa'));
  const row = report.analysis.rows[0];
  assert.deepEqual(row.coverage,{covered:0,possible:3});
  assert.equal(row.total,130);
  assert.equal(row.uncached,70);
  r.members[0].usage = {total:1,uncached:2};
  assert.ok(!isSquadReport(report,'session','qa'));
  r.members[0].usage = null;
  const refreshed = {...raw, ...projectSquadReport(raw)};
  assert.ok(isSquadReport(refreshed,'session','qa'));
  assert.equal(refreshed.analysis.rows[0].total,null);
  assert.equal(refreshed.analysis.rows[0].uncached,null);
  r.members[0].operations = 2;
  assert.equal(projectSquadReport(raw).analysis.rows[0].coverage,null);
});
