import {test} from 'node:test';
import assert from 'node:assert/strict';
import {usageTurns, orderTurns, readCaptures, readTurn, type Capture} from '../src/loopx/research-turn-costs';
import type {TrajectorySolverUsage} from '../../../../../loopx/control_plane/capabilities/trajectory_assessment_types';
const usage = {turns:[{turn_id:'zero',first_line:1,start:'2026-01-01T00:00:00Z',end:'2026-01-01T00:00:01Z',elapsed_seconds:1,usage:{input_tokens:0,cached_input_tokens:0,uncached_input_tokens:0,output_tokens:0}},
 {turn_id:'input',first_line:3,start:'2026-01-01T00:00:02Z',elapsed_seconds:2,usage:{input_tokens:5000,cached_input_tokens:3000,uncached_input_tokens:2000,output_tokens:10}}],
 interrupted_turns:[{turn_id:'slow',first_line:5,start:'2026-01-01T00:00:00Z',observed_through:'2026-01-01T00:02:00Z',usage:{input_tokens:100,cached_input_tokens:60,uncached_input_tokens:40,output_tokens:2}}],
 incomplete_turn:{turn_id:'unknown',first_line:8,start:'not-observed',observed_through:'not-observed',usage:null}} as TrajectorySolverUsage;
test('original order, observed ranking, zero and unknown stay distinct; cached is not added',()=>{
 const rows=usageTurns(usage);assert.deepEqual(rows.map(r=>r.id),['zero','input','slow','unknown']);
 assert.equal(orderTurns(rows,'input')[0].id,'input');assert.equal(orderTurns(rows,'elapsed')[0].id,'slow');
 assert.equal(rows[0].usage?.input_tokens,0);assert.equal(rows[1].usage?.input_tokens,5000);assert.equal(rows[3].usage,null);assert.equal(rows[3].seconds,null);assert(rows[2].partial);
});
test('capture reader rejects a mismatched Goal and preserves HTTP source errors',async()=>{
 const saved=globalThis.fetch;
 try {globalThis.fetch=async()=>new Response(JSON.stringify({catalog:{packs:[{scope:{goal_id:'other'}}]},pack:null}));await assert.rejects(readCaptures(undefined,'g',null,new AbortController().signal),/scope mismatch/);
 globalThis.fetch=async()=>new Response(JSON.stringify({ok:false,error:'Source changed',error_code:'source_changed'}),{status:409});await assert.rejects(readCaptures(undefined,'g',null,new AbortController().signal),/Source changed/);
 }finally{globalThis.fetch=saved;}
});
test('counter evidence binds exact capture and Turn and only projects counter facts',async()=>{
 const saved=globalThis.fetch;const pack={pack_id:'p',analysis_key:'key',solver_usage:{artifact_sha256:'digest'}} as Capture;
 const response={evidence_kind:'usage_counters',applicability:'current',text:JSON.stringify({turn_id:'t',artifact_sha256:'digest',events:[{line:2,payload:{type:'token_count',raw_message:'PRIVATE',info:{total_token_usage:{input_tokens:0,output_tokens:7,prompt:'PRIVATE'}}}}]})};
 try{globalThis.fetch=async()=>new Response(JSON.stringify(response));const text=await readTurn(undefined,'g',pack,'t',new AbortController().signal);assert(!text.includes('PRIVATE'));assert.match(text,/"input_tokens": 0/);
 await assert.rejects(readTurn(undefined,'g',pack,'other',new AbortController().signal),/mismatch/);
 }finally{globalThis.fetch=saved;}
});

test('capture and bounded evidence use the pinned selected machine; superseded reads are discarded',async()=>{
 const {setLoopxHostId}=await import('../src/loopx/host-url');
 const saved=globalThis.fetch;const calls:string[]=[];const signal=new AbortController().signal;
 const pack={pack_id:'p',analysis_key:'key',scope:{goal_id:'g'},solver_usage:{artifact_sha256:'digest'}} as Capture;
 try{
  setLoopxHostId('fixture-node');
  globalThis.fetch=async url=>{calls.push(String(url));return new Response(JSON.stringify(String(url).includes('usage-turn')?{evidence_kind:'usage_counters',applicability:'current',text:JSON.stringify({turn_id:'t',artifact_sha256:'digest',events:[]})}:{catalog:{packs:[pack]},pack}));};
  await readCaptures(undefined,'g',null,signal,'fixture-node');
  await readTurn(undefined,'g',pack,'t',signal,'fixture-node');
  assert(calls.every(url=>url.startsWith('/api/hosts/fixture-node/proxy/loopx/api/chat/research-analysis')));
  setLoopxHostId(null);
  await assert.rejects(readTurn(undefined,'g',pack,'t',signal,'fixture-node'),/machine changed/);assert.equal(calls.length,2);
  setLoopxHostId('fixture-node');
  globalThis.fetch=async()=>{setLoopxHostId(null);return new Response(JSON.stringify({catalog:{packs:[pack]},pack}));};
  await assert.rejects(readCaptures(undefined,'g',null,signal,'fixture-node'),/machine changed/);
 }finally{globalThis.fetch=saved;setLoopxHostId(null);}
});
