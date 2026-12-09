import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {execFileSync} from 'node:child_process';
import {mkdtemp, mkdir, rm, readFile, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {startHistoryOwner} from '../../../examples/personal-workspace-browser/research-history.mjs';
import {startDaemon, openUi, launchBrowser, linkDaemon} from '../packages/e2e/harness.mjs';
const root = fileURLToPath(new URL('../../../', import.meta.url));
const directory = await mkdtemp(resolve(tmpdir(), 'workbench-turn-costs-'));
const shots = process.env.LOOPX_RESEARCH_SHOTS;
const remote = process.env.LOOPX_RESEARCH_REMOTE === '1';
let owner, hub, browser, node, stub, machine; const localReads=[];
try {
 const fixture = resolve(directory, 'capture.json');
 execFileSync(resolve(root,'.venv/bin/python'), ['apps/workbench/scripts/research-turn-costs-fixture.py',fixture], {cwd:root});
 const otherFixture=resolve(directory,'other.json');
 execFileSync(resolve(root,'.venv/bin/python'), ['apps/workbench/scripts/research-turn-costs-fixture.py',otherFixture,'other-goal'], {cwd:root});
 owner = await startHistoryOwner([fixture,otherFixture]);
 hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:owner.base});
 if(remote){
  node=hub;
  stub=createServer((req,res)=>{if(req.url.includes('research-analysis'))localReads.push(req.url);res.writeHead(503,{'Content-Type':'application/json'});res.end(JSON.stringify({ok:false,error:'Synthetic hub has no Core'}));});
  await new Promise(resolve=>stub.listen(0,'127.0.0.1',resolve));
  hub=await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`});
  machine=await linkDaemon(hub,node,'fixture-node');
 }
 browser = await launchBrowser();
 for (const width of [1280,390]) for (const theme of ['light','dark']) {
  const context = await browser.newContext({viewport:{width,height:900},colorScheme:theme});
  const page = await context.newPage(); const writes=[]; const usageReads=[];
  page.on('request',r=>{if(r.url().includes('/research-analysis'))usageReads.push(r.url());});
  page.on('request',r=>{if(r.method()==='POST')writes.push(r.url());});
  await page.addInitScript(theme=>localStorage.setItem('calli.appearance',JSON.stringify({mode:theme,palette:'codex'})),theme);
  await openUi(page,hub);
  const choose=async name=>{const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:name});await tab.waitFor({state:'attached'});if(!await tab.isVisible())await page.locator('.menu-btn').click();await tab.click();};
  if(remote)await choose('fixture-node');
  await page.goto(`${hub.base}/#/steward?goal=synthetic-cost-study&section=research`);
  await page.locator('.goal-research').waitFor();
  const research=page.locator('.goal-research');
  await research.locator('.goal-research-group').first().waitFor();
  assert.equal(await research.locator('.goal-research-group').count(),2);
  const trigger=research.getByRole('button',{name:'逐 Turn 用量',exact:true});
  if(process.env.LOOPX_EXPECT_REVIEWED){
    assert.equal(await trigger.count(),0);await page.locator('.research-turn-costs summary').click();
    await page.locator('.research-turn-costs li').first().waitFor();
    assert((await research.boundingBox()).y>900,'reviewed head pushes comparison outside viewport');
    console.log('REVIEWED: expanded usage precedes populated Explore and displaces comparisons');await context.close();continue;
  }
  await trigger.waitFor();assert.equal(usageReads.length,0,'usage is not loaded before explicit open');
  await research.scrollIntoViewIfNeeded();
  const firstGroup=await research.locator('.goal-research-group').first().boundingBox();assert(firstGroup.y>=0 && firstGroup.y<900,'default viewport shows populated comparison');
  if(shots){await mkdir(shots,{recursive:true});await page.screenshot({path:resolve(shots,`default-${width}-${theme}.png`)});}
  await research.getByRole('button',{name:'结论与历程',exact:true}).click();
  await research.getByText('Awaiting controlled follow-up',{exact:false}).waitFor();
  assert.equal(await research.locator('.goal-research-card').count(),2);
  await research.getByRole('button',{name:'多臂对比',exact:true}).click();
  await research.getByRole('button',{name:'candidate:variant',exact:true}).click();
  await trigger.scrollIntoViewIfNeeded();await trigger.focus();
  const before=await research.boundingBox();
  await trigger.click();
  const dialog=page.getByRole('dialog',{name:'逐 Turn 用量',exact:true});
  const costs=dialog.locator('.research-turn-costs');
  const rows=costs.locator('li'); await rows.first().waitFor();
  assert(await dialog.evaluate(el=>el.contains(document.activeElement)),'detail owns focus');
  await page.keyboard.press('Shift+Tab');await page.keyboard.press('Tab');
  assert(await dialog.evaluate(el=>el.contains(document.activeElement)),'Tab stays inside detail');
  await costs.getByRole('button',{name:'Second capture',exact:true}).click();await page.getByRole('button',{name:'Observed session',exact:true}).click();await costs.getByRole('button',{name:'Observed session',exact:true}).waitFor();await rows.first().waitFor();
  assert.match(await rows.first().innerText(),/Turn 3/);assert.match(await rows.first().innerText(),/5,000/);
  await costs.getByRole('button',{name:'输入最多',exact:true}).click();
  await page.getByRole('button',{name:'耗时最长',exact:true}).click();
  assert.match(await rows.first().innerText(),/Turn 7.*未完成/s);
  await rows.first().getByRole('button',{name:'计数证据',exact:true}).click();
  const evidence=costs.getByRole('region',{name:'计数证据'});await evidence.locator('pre').waitFor();
  assert.match(await evidence.innerText(),/turn-7/);assert.match(await evidence.innerText(),/turn_aborted/);assert.match(await evidence.innerText(),/token_count/);
  assert(!(await costs.innerText()).includes('SENSITIVE_TEXT_NOT_FOR_BROWSER'));
  if(shots){await mkdir(shots,{recursive:true});await costs.scrollIntoViewIfNeeded();await page.screenshot({path:resolve(shots,`turns-${width}-${theme}.png`)});}
  await evidence.focus();await page.keyboard.press('Escape');assert.equal(await evidence.count(),0);assert.equal(await dialog.count(),1);
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await dialog.waitFor({state:'detached'});
  assert(await trigger.evaluate(el=>document.activeElement===el),'closing restores trigger focus');
  assert.equal(await research.getByRole('button',{name:'candidate:variant',exact:true}).getAttribute('aria-pressed'),'true','comparison selection retained');
  const after=await research.boundingBox();assert(Math.abs(after.y-before.y)<2,'comparison scroll position retained');
  await trigger.click();await rows.first().waitFor();
  await costs.getByRole('button',{name:'Second capture',exact:true}).click();await page.getByRole('button',{name:'Observed session',exact:true}).click();await costs.getByRole('button',{name:'Observed session',exact:true}).waitFor();
  await costs.getByRole('button',{name:'输入最多',exact:true}).click(); await page.getByRole('button',{name:'耗时最长',exact:true}).click();
  await costs.getByRole('button',{name:'耗时最长',exact:true}).click(); await page.getByRole('button',{name:'原始顺序',exact:true}).click();
  assert.match(await rows.first().innerText(),/Turn 1/);assert.match(await rows.first().innerText(),/输入\n0/);
  await costs.getByRole('button',{name:'下一页',exact:true}).click();assert.match(await rows.last().innerText(),/Turn 11.*未知/s);
  await rows.last().getByRole('button',{name:'计数证据',exact:true}).click();await evidence.locator('pre').waitFor();assert.match(await evidence.innerText(),/unfinished/);
  // Supersede an evidence response immediately before the consumer receives it.
  await evidence.getByRole('button',{name:'关闭证据'}).click();
  let release; const held=new Promise(r=>release=r); let ready; const arrived=new Promise(r=>ready=r);
  await page.route('**/research-analysis/usage-turn?*',async route=>{const response=await route.fetch();ready();await held;await route.fulfill({response});},{times:1});
  await rows.last().getByRole('button',{name:'计数证据',exact:true}).click();await arrived;
  await costs.getByRole('button',{name:'Observed session',exact:true}).click();await page.getByRole('button',{name:'Second capture',exact:true}).click();
  await costs.getByRole('button',{name:'Second capture',exact:true}).waitFor();release();await page.waitForTimeout(100);assert.equal(await evidence.count(),0);
  const usagePath=owner.analysis_sources.find(source=>source.index===1).usage_path;
  const original=await readFile(usagePath);await writeFile(usagePath,Buffer.concat([original,Buffer.from('\n')]));
  await rows.first().getByRole('button',{name:'计数证据',exact:true}).click();
  await evidence.getByRole('alert').waitFor();assert.equal(await evidence.locator('pre').count(),0);
  await writeFile(usagePath,original);
  let releaseCapture;const captureHeld=new Promise(r=>releaseCapture=r);let captureReady;const captureArrived=new Promise(r=>captureReady=r);
  await page.route('**/research-analysis?*',async route=>{const response=await route.fetch();captureReady();await captureHeld;await route.fulfill({response});},{times:1});
  await costs.getByRole('button',{name:'重新读取',exact:true}).click();await captureArrived;
  await page.goto(`${hub.base}/#/steward?goal=other-goal&section=research`);await page.locator('.goal-research').getByRole('button',{name:'逐 Turn 用量',exact:true}).click();
  await costs.getByRole('button',{name:'Other second capture',exact:true}).waitFor();releaseCapture();await page.waitForTimeout(100);
  assert.equal(await costs.getByRole('button',{name:'Second capture',exact:true}).count(),0);
  if(remote){
   let releaseMachine;const machineHeld=new Promise(r=>releaseMachine=r);let machineReady;const machineArrived=new Promise(r=>machineReady=r);
   await page.route('**/research-analysis?*',async route=>{const response=await route.fetch();machineReady();await machineHeld;await route.fulfill({response});},{times:1});
   await costs.getByRole('button',{name:'重新读取',exact:true}).click();await machineArrived;
   await dialog.getByRole('button',{name:'关闭',exact:true}).click();
   await page.goto(`${hub.base}/#/machines`);
   await choose('本机');releaseMachine();await page.waitForTimeout(100);assert.equal(await page.locator('.research-turn-costs').count(),0);
   await choose('fixture-node');
   await page.goto(`${hub.base}/#/steward?goal=synthetic-cost-study&section=research`);
   await page.locator('.goal-research').waitFor();
   assert.equal(await page.locator('.research-turn-costs').count(),0,'switching does not reopen old evidence');
   assert(usageReads.every(url=>new URL(url).pathname.startsWith(`/api/hosts/${machine.id}/proxy/loopx/`)),'capture and evidence stay on selected machine');
   if(width===390 && theme==='dark'){
    await page.locator('.goal-research').getByRole('button',{name:'逐 Turn 用量',exact:true}).click();await rows.first().waitFor();
    await node.stop();node=undefined;
    await page.waitForFunction(()=>!document.querySelector('.research-turn-costs'),{},{timeout:20000});
   }
  }
  assert.deepEqual(writes,[]);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await context.close();
 }
 assert.deepEqual(localReads,[]);
 const state=await(await fetch(`${owner.base}/fixture/readback`)).json();assert.equal(state.mutation_attempts,0);assert.equal(state.source_unchanged,true);
 console.log(process.env.LOOPX_EXPECT_REVIEWED ? 'PASS: reviewed inline layout displaces populated Explore at both widths/themes' : 'PASS: registered Core capture, input/elapsed ranking, zero/unknown, partial evidence, capture/Goal isolation, no writes; desktop/narrow light/dark');
} finally {await browser?.close();await hub?.stop();await node?.stop();if(stub)await new Promise(resolve=>stub.close(resolve));await owner?.close();await rm(directory,{recursive:true,force:true});}
