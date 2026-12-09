import {test} from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import {act,create,type ReactTestRenderer} from 'react-test-renderer';
import {ResearchTurnCosts,ResearchTurnCostsContent} from '../src/components/ResearchTurnCosts';
(globalThis as unknown as {React:typeof React}).React=React;
const flush=()=>new Promise<void>(resolve=>setImmediate(resolve));
const body=(goal:string,title:string)=>{const pack={pack_id:title,title,scope:{goal_id:goal},analysis_key:'k'};return {catalog:{packs:[pack]},pack};};
test('collapsed reads nothing; closing/reopening fences late capture responses',async()=>{
 const original=globalThis.fetch;const pending:Array<(response:Response)=>void>=[];let renderer:ReactTestRenderer|undefined;
 globalThis.fetch=async()=>new Promise<Response>(resolve=>pending.push(resolve));
 try{
  await act(async()=>{renderer=create(React.createElement(ResearchTurnCosts,{goalId:'a',key:'a'}));});assert.equal(pending.length,0);
  await act(async()=>renderer!.update(React.createElement(ResearchTurnCostsContent,{goalId:'a',key:'first'})));assert.equal(pending.length,1);
  await act(async()=>renderer!.update(React.createElement(ResearchTurnCosts,{goalId:'a',key:'closed'})));
  await act(async()=>renderer!.update(React.createElement(ResearchTurnCostsContent,{goalId:'a',key:'second'})));assert.equal(pending.length,2);
  await act(async()=>{pending[1](new Response(JSON.stringify(body('a','new'))));await flush();});
  await act(async()=>{pending[0](new Response(JSON.stringify(body('a','stale'))));await flush();});
  assert(JSON.stringify(renderer!.toJSON()).includes('new'));assert(!JSON.stringify(renderer!.toJSON()).includes('stale'));
  await act(async()=>renderer!.root.findAllByType('button').find(b=>b.children.includes('重新读取'))!.props.onClick());
  await act(async()=>renderer!.update(React.createElement(ResearchTurnCosts,{goalId:'b',key:'b'})));
  assert.equal(renderer!.root.findAllByType(ResearchTurnCostsContent).length,0);
  await act(async()=>renderer!.update(React.createElement(ResearchTurnCostsContent,{goalId:'b',key:'b-open'})));
  await act(async()=>{pending[3](new Response(JSON.stringify(body('b','second'))));await flush();pending[2](new Response(JSON.stringify(body('a','old-goal'))));await flush();});
  assert(JSON.stringify(renderer!.toJSON()).includes('second'));assert(!JSON.stringify(renderer!.toJSON()).includes('old-goal'));
 }finally{await act(async()=>renderer?.unmount());globalThis.fetch=original;}
});
