import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {execFileSync} from 'node:child_process';
import {mkdtemp, mkdir, rm, readFile, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {startHistoryOwner} from '../../../examples/personal-workspace-browser/research-history.mjs';
import {startDaemon, openUi, launchBrowser, linkDaemon} from '../packages/e2e/harness.mjs';
const root=fileURLToPath(new URL('../../../',import.meta.url));
const directory=await mkdtemp(resolve(tmpdir(),'workbench-usage-comparison-'));
const remote=process.env.LOOPX_RESEARCH_REMOTE==='1';
const shots=process.env.LOOPX_RESEARCH_SHOTS;
const builtIndex = await readFile(resolve(root, 'apps/workbench/packages/web/dist/index.html'));
let owner,hub,node,stub,browser,machine;
const fallback=[];
try {
 const fixture=resolve(directory,'capture.json'), other=resolve(directory,'other.json');
 for(const [file,goal] of [[fixture,'synthetic-cost-study'],[other,'other-goal']]) execFileSync(resolve(root,'.venv/bin/python'),['apps/workbench/scripts/research-usage-comparison-fixture.py',file,goal],{cwd:root});
 owner=await startHistoryOwner([fixture,other]);
 hub=await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:owner.base});
 if(remote){
  node=hub;stub=createServer((req,res)=>{if(req.url.includes('research-analysis'))fallback.push(req.url);res.writeHead(503,{'Content-Type':'application/json'});res.end(JSON.stringify({ok:false,error:'Synthetic unavailable Core'}));});
  await new Promise(r=>stub.listen(0,'127.0.0.1',r));
  hub=await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`});
  machine=await linkDaemon(hub,node,'fixture-node');
 }
 browser=await launchBrowser();
 for(const width of [1280,390]) for(const theme of ['light','dark']){
  const context=await browser.newContext({viewport:{width,height:900},colorScheme:theme});
  try{
   const page=await context.newPage(), reads=[], writes=[];
   page.on('request',r=>{if(r.url().includes('/research-analysis'))reads.push(r.url());if(r.method()==='POST')writes.push(r.url());});
   await page.addInitScript(theme=>localStorage.setItem('calli.appearance',JSON.stringify({mode:theme,palette:'codex'})),theme);
   await openUi(page,hub);
   const chooseHost=async name=>{const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:name});await tab.waitFor({state:'attached'});if(!await tab.isVisible())await page.locator('.menu-btn').click();await tab.click();};
   if(remote)await chooseHost('fixture-node');
   await page.goto(`${hub.base}/#/steward?goal=synthetic-cost-study&section=research`);
   const research=page.locator('.goal-research');await research.locator('.goal-research-group').first().waitFor();
   const trigger=research.getByRole('button',{name:'捕获用量对比',exact:true});
   assert.equal(reads.length,0,'Explore remains first; no capture reads before open');
   if(process.env.LOOPX_EXPECT_NO_COMPARISON){assert.equal(await trigger.count(),0);console.log(`BASELINE ${width}/${theme}: populated Explore has no capture comparison`);continue;}
   await page.evaluate(async () => {
    await document.fonts.ready;
    // Measure the retained reading position after machine/navigation transitions settle.
    await Promise.all(document.getAnimations().filter(animation => animation.effect?.getComputedTiming().endTime !== Infinity)
      .map(animation => animation.finished.catch(() => {})));
   });
   await trigger.scrollIntoViewIfNeeded();await trigger.focus();
   if(shots){await mkdir(shots,{recursive:true});await page.screenshot({path:resolve(shots,`overview-${width}-${theme}.png`)});}
   const before=await research.boundingBox();await page.keyboard.press('Enter');
   const dialog=page.getByRole('dialog',{name:'捕获用量对比',exact:true});
   const pick=async(side,title)=>{await dialog.getByRole('button',{name:new RegExp(`^${side}:`)}).click();await page.getByRole('button',{name:new RegExp(`^${title}`)}).click();};
   await dialog.getByRole('button',{name:/^当前捕获:/}).waitFor();
   // Catalog can be populated after the dialog mounts.
   await page.waitForFunction(()=>document.querySelector('.research-usage-comparison')?.textContent.includes('选择另一份已登记捕获'));
   assert.equal(reads.filter(url=>url.includes('compare_pack_id')).length,0,'no inferred comparison pair');
   await pick('当前捕获','Current');await pick('参考捕获','Reference');
   const row=key=>dialog.locator(`[data-measure="${key}"]`);
   await row('command').waitFor();
   assert.deepEqual(await row('total').locator('td').allTextContents(),['160','160','0']);
   assert.deepEqual(await row('cached').locator('td').allTextContents(),['90','90','0']);
   assert.deepEqual(await row('uncached').locator('td').allTextContents(),['70','70','0']);
   assert.deepEqual(await row('command').locator('td').allTextContents(),['100','40','+60']);
   assert.deepEqual(await row('commandCached').locator('td').allTextContents(),['60','20','+40']);
   assert.deepEqual(await row('commandUncached').locator('td').allTextContents(),['40','20','+20']);
   assert.deepEqual(await row('control').locator('td').allTextContents(),['未知','未知','未知']);
   assert(!(await dialog.innerText()).includes('SYNTHETIC-PRIVATE-DO-NOT-TRANSPORT'));
   assert(await dialog.evaluate(el=>el.contains(document.activeElement)));
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   for(const target of [dialog,dialog.getByRole('button',{name:'关闭',exact:true}),dialog.locator('table')]){const box=await target.boundingBox();assert(box.x>=0 && box.x+box.width<=width+1,'all columns and close control fit the viewport');}
   assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'dialog has no clipped content');
   if(shots){await mkdir(shots,{recursive:true});await page.screenshot({path:resolve(shots,`comparison-${width}-${theme}.png`)});}
   await pick('参考捕获','Zero commands');await page.waitForFunction(()=>document.querySelector('[data-measure="command"] td:nth-child(3)')?.textContent==='0');
   assert.deepEqual(await row('command').locator('td').allTextContents(),['100','0','+100']);
   await pick('参考捕获','Unknown commands');await page.waitForFunction(()=>document.querySelector('[data-measure="command"] td:nth-child(3)')?.textContent==='未知');
   assert.deepEqual(await row('command').locator('td').allTextContents(),['100','未知','未知']);
   await pick('参考捕获','Partial attribution');await page.waitForFunction(()=>document.querySelector('[data-measure="control"] td:nth-child(3)')?.textContent==='0');
   assert.deepEqual(await row('control').locator('td').allTextContents(),['未知','0','未知']);await dialog.getByText(/仅部分请求/).waitFor();
   await pick('参考捕获','Unreconciled');await dialog.getByText('request_coverage_unavailable',{exact:true}).waitFor();assert.equal(await row('total').count(),0);
   await pick('参考捕获','Other revision');await dialog.getByText('capture_scope_mismatch',{exact:true}).waitFor();
   await pick('参考捕获','Reference');await row('total').waitFor();
   const source=owner.analysis_sources.find(s=>s.goal_id==='synthetic-cost-study'&&s.index===0).usage_path;
   const original=await readFile(source);await writeFile(source,Buffer.concat([original,Buffer.from('\n')]));
   await pick('参考捕获','Zero commands');await dialog.getByText('source_unavailable_or_changed',{exact:true}).waitFor();assert.equal(await row('total').count(),0);await writeFile(source,original);
   await dialog.getByRole('button',{name:'关闭',exact:true}).click();await dialog.waitFor({state:'detached'});
   assert(await trigger.evaluate(el=>el===document.activeElement),'trigger focus restored');const after=await research.boundingBox();assert(Math.abs(before.y-after.y)<2,`comparison position retained: ${before.y} -> ${after.y}`);
   await trigger.click();await page.waitForFunction(()=>document.querySelector('.research-usage-comparison')?.textContent.includes('选择另一份已登记捕获'));
   await pick('当前捕获','Current');
   const holdNext = async () => {
    let release, arrive, finish;
    const held = new Promise(r => release = r), reached = new Promise(r => arrive = r), delivered = new Promise(r => finish = r);
    await page.route('**/research-analysis?*compare_pack_id=*', async route => {
      const response = await route.fetch(); arrive(); await held;
      try { await route.fulfill({ response }); } finally { finish(); }
    }, { times: 1 });
    return { reached, release: async () => { release(); await delivered; await page.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))); } };
   };
   const selection = await holdNext();
   await pick('参考捕获','Reference'); await selection.reached;
   await pick('参考捕获','Zero commands'); await row('command').waitFor();
   assert.equal((await row('command').locator('td').allTextContents())[1],'0');
   await selection.release();
   assert.equal((await row('command').locator('td').allTextContents())[1],'0','old comparison cannot replace newer choice');
   const goalChange = await holdNext();
   await pick('参考捕获','Reference'); await goalChange.reached;
   await page.goto(`${hub.base}/#/steward?goal=other-goal&section=research`);
   await page.locator('.goal-research-group').first().waitFor(); await goalChange.release();
   assert.equal(await dialog.count(),0,'late result after Goal change cannot reopen detail');
   await page.locator('.goal-research').getByRole('button',{name:'捕获用量对比',exact:true}).click();
   await page.waitForFunction(()=>document.querySelector('.research-usage-comparison')?.textContent.includes('选择另一份已登记捕获'));
   assert.equal(await row('total').count(),0,'other Goal has no inherited comparison');
   await pick('当前捕获','Current');await pick('参考捕获','Reference');await row('total').waitFor();
   if(remote){
    const hostChange = await holdNext();
    await pick('参考捕获','Zero commands');await hostChange.reached;
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
    await page.goto(`${hub.base}/#/machines`);await chooseHost('本机');await hostChange.release();
    assert.equal(await dialog.count(),0,'late result after machine change cannot reopen detail');
    await chooseHost('fixture-node');
    await page.goto(`${hub.base}/#/steward?goal=synthetic-cost-study&section=research`);
    await page.locator('.goal-research-group').first().waitFor();
    assert.equal(await dialog.count(),0,'machine selection does not resume old comparison');
    if(width===390 && theme==='dark'){
     await page.locator('.goal-research').getByRole('button',{name:'捕获用量对比',exact:true}).click();
     await page.waitForFunction(()=>document.querySelector('.research-usage-comparison')?.textContent.includes('选择另一份已登记捕获'));
     await node.stop();node=undefined;
     await dialog.waitFor({state:'detached',timeout:20000});
    }
    assert(reads.every(url=>new URL(url).pathname.startsWith(`/api/hosts/${machine.id}/proxy/loopx/`)));
   }
   assert.deepEqual(writes,[]);
   console.log(`PASS ${remote?'relay':'local'} ${width}/${theme}: exact native deltas, zero/unknown, refusal, source change, selection isolation, focus and zero writes`);
  }finally{await context.close();}
 }
 assert.deepEqual(await readFile(resolve(root, 'apps/workbench/packages/web/dist/index.html')), builtIndex, 'packaged assets stay fixed throughout the run');
 assert.deepEqual(fallback,[]);
 const state=await(await fetch(`${owner.base}/fixture/readback`)).json();assert.equal(state.mutation_attempts,0);assert.equal(state.source_unchanged,true);
}finally{await browser?.close();await hub?.stop();await node?.stop();if(stub)await new Promise(r=>stub.close(r));await owner?.close();await rm(directory,{recursive:true,force:true});}
