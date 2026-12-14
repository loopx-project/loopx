import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { compareTrajectoryUsage, type TrajectoryUsageCapture } from '../../../../../loopx/control_plane/capabilities/trajectory_usage_comparison';
import { readCaptureComparison } from '../src/loopx/research-turn-costs';
import { setLoopxHostId } from '../src/loopx/host-url';
import { ComparisonResult } from '../src/components/ResearchUsageComparison';
(globalThis as unknown as {React: typeof React}).React = React;
function capture(id: string, input: number): TrajectoryUsageCapture {
  return { pack_id: id, title: id, scope: { goal_id: 'g', case_id: 'case', revision: 'fixed', window: 'episode', run_id: id },
    solver_usage: { artifact: 'synthetic.jsonl', artifact_sha256: id, applicability: 'current', reason_code: null,
      projection: { session_id: id, method: 'fixture', start: '2026-01-01T00:00:00Z', end: '2026-01-01T00:01:00Z',
        request_coverage: { status: 'verified', method: 'fixture', unique_requests: 2, all_requests: { input_tokens: input, cached_input_tokens: 0, output_tokens: 0 } },
        loopx_input: { status: 'partial', method: 'fixture', loopx_input_tokens: 0, input_fraction: null, attributed_requests: 1 },
      } as unknown as NonNullable<TrajectoryUsageCapture['solver_usage']>['projection'] } };
}
const left = capture('left', 100), right = capture('right', 40);
test('renderer preserves owner zero/unknown/partial without summing overlapping counters', () => {
  const value = compareTrajectoryUsage(left, right);
  assert.equal(value.status, 'observed');
  const html = renderToStaticMarkup(React.createElement(ComparisonResult, { value }));
  assert.match(html, /data-measure="total".*?<td>100<\/td><td>40<\/td><td>\+60<\/td>/s);
  assert.match(html, /data-measure="control".*?<td>0<\/td><td>0<\/td><td>未知<\/td>/s);
  assert.match(html, /data-measure="command".*?<td>未知<\/td>/s);
  assert.match(html, /仅部分请求/); assert.match(html, /不可相加/); assert.match(html, /不代表因果收益/);
});
test('comparison uses GET on the pinned machine and preserves the owner result', async () => {
  const saved = globalThis.fetch; const calls: string[] = [];
  const expected = compareTrajectoryUsage(left, right); setLoopxHostId('selected');
  try {
    globalThis.fetch = async (url, init) => { calls.push(String(url)); assert.equal(init?.method, undefined); return Response.json({ok:true,comparison:expected}); };
    assert.deepEqual(await readCaptureComparison('synthetic','g',left,right,new AbortController().signal,'selected'),expected);
    assert.match(calls[0], /^\/api\/hosts\/selected\/proxy\/loopx\/api\/chat\/research-analysis\?/);
    assert.match(calls[0], /pack_id=left&compare_pack_id=right/);
    setLoopxHostId(null);
    await assert.rejects(readCaptureComparison('synthetic','g',left,right,new AbortController().signal,'selected'),/machine changed/);
    assert.equal(calls.length,1);
  } finally { globalThis.fetch=saved;setLoopxHostId(null); }
});
test('changed source, wrong selection and late machine responses cannot publish a comparison', async () => {
  const saved=globalThis.fetch; const value=compareTrajectoryUsage(left,right);
  assert.equal(value.status,'observed');
  try {
    for(const patch of [{...value,left:{...value.left,pack_id:'different'}},
      {...value,left:{...value.left,source:{...value.left.source,sha256:'changed'}}},
      {...value,right:{...value.right,source:{...value.right.source,scope:{...value.right.source.scope,goal_id:'different'}}}}]){
      globalThis.fetch=async()=>Response.json({comparison:patch});
      await assert.rejects(readCaptureComparison(undefined,'g',left,right,new AbortController().signal,null),/source changed/);
    }
    globalThis.fetch=async()=>{setLoopxHostId('new');return Response.json({comparison:value});};
    await assert.rejects(readCaptureComparison(undefined,'g',left,right,new AbortController().signal,null),/machine changed/);
  } finally {globalThis.fetch=saved;setLoopxHostId(null);}
});
test('coverage refusal stays unavailable instead of falling back to totals or zero',async()=>{
 const saved=globalThis.fetch;
 try{
  const comparison={method:'trajectory_usage_comparison_v1',status:'unavailable',reason:'request_coverage_unavailable'};
  globalThis.fetch=async()=>Response.json({comparison});
  assert.deepEqual(await readCaptureComparison(undefined,'g',left,right,new AbortController().signal,null),comparison);
  globalThis.fetch=async()=>Response.json({ok:false,error:'Source changed',error_code:'source_changed'},{status:409});
  await assert.rejects(readCaptureComparison(undefined,'g',left,right,new AbortController().signal,null),/Source changed/);
 }finally{globalThis.fetch=saved;}
});
