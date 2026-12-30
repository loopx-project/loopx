import assert from 'node:assert/strict';
import test from 'node:test';
import { downstream, flowLinks, layout, relationships, transitions, usable, type FlowNode, type Dependency } from '../src/loopx/artifact-flow.js';

function node(id:string):FlowNode {
  return {agent_id:id,operation_id:id,status:'accepted',result:{...relationships({}),
    artifacts:[{ref:id,sha256:'a'.repeat(64),text:'',}],status:'accepted',error:null,failedCheck:false}};
}
function input(id:string,relation:Dependency['relation']='uses'):Dependency {
  return {operation_id:id,ref:id,sha256:'a'.repeat(64),state:'current',relation};
}

test('impact follows declared uses only and matches the exact revision while leaving unrelated work outside',()=>{
  const [a,b,c,next,unrelated,reply]=['base','test','decision','patch','independent','note'].map(node);
  const nodes=[a,b,c,next,unrelated,reply];
  b.result!.dependencies=[input('base')];
  c.result!.dependencies=[input('test')];
  next.result!.dependencies=[input('base','revises')];
  next.result!.artifacts[0].sha256='b'.repeat(64);
  reply.result!.dependencies=[input('base','responds_to')];
  const links=flowLinks(nodes);
  assert.deepEqual([...downstream(links,a)],[b,c]);
  assert.deepEqual([...downstream(links,a,{ref:'other',sha256:'a'.repeat(64)})],[]);
  assert.equal(links.filter(l=>l.adopted).length,0);
  const single=transitions(nodes,links)[0];
  assert.equal(single.consumer,b);
  assert.equal(single.report,b.result!.artifacts[0]);
  b.result!.artifacts.push({ref:'second',sha256:'c'.repeat(64),text:''});
  const multiple=transitions(nodes,flowLinks(nodes))[0];
  assert.equal(multiple.consumer,b);
  assert.equal(multiple.report,undefined);
  assert.equal(multiple.successor,undefined);
  assert.deepEqual([...downstream(flowLinks(nodes),a)],[b,c]);
  b.result!.artifacts.pop();
  assert.equal(layout(nodes,links).length,3);
  const rerun=node('new-report');
  rerun.result!.dependencies=[{...input('patch'),sha256:'b'.repeat(64)},input('test','revises')];
  nodes.push(rerun);
  assert.equal(transitions(nodes,flowLinks(nodes))[0].successor,rerun);
  rerun.result!.dependencies[0].state='unavailable';
  assert.equal(transitions(nodes,flowLinks(nodes))[0].successor,undefined);
  next.result!.dependencies[0].sha256='c'.repeat(64);
  assert.equal(transitions(nodes,flowLinks(nodes)).length,0);
});

test('adoption requires an explicit exact record and a usable consumer',()=>{
  const [a,b]=['first','second'].map(node);
  b.result!.dependencies=[input('first')];
  a.result!.adoptions=[{consumer_operation_id:'second',state:'current',source_artifacts:[input('first')]}];
  assert.ok(flowLinks([a,b])[0].adopted);
  b.result!.use={state:'unavailable',reason:'source_version_changed'};
  assert.ok(!usable(b));
  assert.ok(!flowLinks([a,b])[0].adopted);
  assert.equal(usable({...a,result:undefined}),false);
  assert.throws(()=>relationships({dependencies:[input('first')]}));
  assert.throws(()=>relationships({dependencies:[{...input('first'),relation:'guess'}],current_use:{state:'current'}}));
});

test('bad cycles cannot spin the impact or layout walk',()=>{
  const [a,b]=['first','second'].map(node);
  a.result!.dependencies=[input('second')];
  b.result!.dependencies=[input('first')];
  const links=flowLinks([a,b]);
  assert.deepEqual([...downstream(links,a)],[b]);
  assert.deepEqual(layout([a,b],links),[[a,b]]);
});
