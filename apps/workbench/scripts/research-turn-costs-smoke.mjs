import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtemp, mkdir, rm, readFile, writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {startHistoryOwner} from '../../../examples/personal-workspace-browser/research-history.mjs';
import {startDaemon, openUi, launchBrowser} from '../packages/e2e/harness.mjs';
const root = fileURLToPath(new URL('../../../', import.meta.url));
const directory = await mkdtemp(resolve(tmpdir(), 'workbench-turn-costs-'));
const shots = process.env.LOOPX_RESEARCH_SHOTS;
let owner, hub, browser;
try {
 const fixture = resolve(directory, 'capture.json');
 execFileSync(resolve(root,'.venv/bin/python'), ['apps/workbench/scripts/research-turn-costs-fixture.py',fixture], {cwd:root});
 const otherFixture=resolve(directory,'other.json');
 execFileSync(resolve(root,'.venv/bin/python'), ['apps/workbench/scripts/research-turn-costs-fixture.py',otherFixture,'other-goal'], {cwd:root});
 owner = await startHistoryOwner([fixture,otherFixture]);
 hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:owner.base});
 browser = await launchBrowser();
 for (const width of [1280,390]) for (const theme of ['light','dark']) {
  const context = await browser.newContext({viewport:{width,height:900},colorScheme:theme});
  const page = await context.newPage(); const writes=[];
  page.on('request',r=>{if(r.method()==='POST')writes.push(r.url());});
  await page.addInitScript(theme=>localStorage.setItem('calli.appearance',JSON.stringify({mode:theme,palette:'codex'})),theme);
  await openUi(page,hub);
  await page.goto(`${hub.base}/#/steward?goal=synthetic-cost-study&section=research`);
  await page.locator('.goal-research').waitFor();
  const costs=page.locator('.research-turn-costs');
  if(process.env.LOOPX_EXPECT_BASE){ if(shots){await mkdir(shots,{recursive:true});await page.screenshot({path:resolve(shots,`before-${width}-${theme}.png`)});} assert.equal(await costs.count(),0); console.log('BASE: Research entry has no captured Turn usage'); await context.close(); continue; }
  await costs.locator('summary').click();
  const rows=costs.locator('li'); await rows.first().waitFor();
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
  await evidence.getByRole('button',{name:'关闭证据'}).click();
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
  await page.goto(`${hub.base}/#/steward?goal=other-goal&section=research`);await costs.locator('summary').click();
  await costs.getByRole('button',{name:'Other second capture',exact:true}).waitFor();releaseCapture();await page.waitForTimeout(100);
  assert.equal(await costs.getByRole('button',{name:'Second capture',exact:true}).count(),0);
  assert.deepEqual(writes,[]);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await context.close();
 }
 const state=await(await fetch(`${owner.base}/fixture/readback`)).json();assert.equal(state.mutation_attempts,0);assert.equal(state.source_unchanged,true);
 console.log(process.env.LOOPX_EXPECT_BASE ? 'PASS: exact baseline entry absence at both widths/themes' : 'PASS: registered Core capture, input/elapsed ranking, zero/unknown, partial evidence, capture/Goal isolation, no writes; desktop/narrow light/dark');
} finally {await browser?.close();await hub?.stop();await owner?.close();await rm(directory,{recursive:true,force:true});}
