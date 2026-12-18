import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, writeFile, mkdtemp, mkdir, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { startDaemon, openUi, launchBrowser, api, linkDaemon } from '../harness.mjs';
const { origin, goalId, remote } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const control = async command => assert.ok((await fetch(origin + '/fixture/control', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ command }) })).ok);
const data = await mkdtemp(join(tmpdir(), 'review-policy-')); const workspace = join(data, 'project'); await mkdir(workspace);
const env = { LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, LOOPX_WORKBENCH_DATA_DIR: data, LOOPX_WORKBENCH_WORKDIRS: workspace,
  LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'pi', adapter: 'pi', command: ['fake-pi'] }] }) };
let target, hub, browser, stub; const localRequests = [];
try {
  target = await startDaemon(env); const threads = [];
  for (const title of ['Read-only review context', 'Project review work', 'Archived work', 'Other Goal work']) {
    const response = await api(target, '/api/threads', { method: 'POST', body: JSON.stringify({ agent: 'pi', cwd: workspace, title }) });
    assert.equal(response.status, 201); threads.push(await response.json());
  }
  assert.equal((await api(target, `/api/threads/${threads[2].id}`, { method: 'PATCH', body: JSON.stringify({ archived: true }) })).status, 200);
  await target.stop(); target = null;
  await writeFile(join(data, 'loopx-threads.json'), JSON.stringify(Object.fromEntries(threads.map((row, i) => [row.id, {
    goalId: i === 3 ? 'other-synthetic-goal' : goalId, goalAgentId: 'pi', managedAgentId: null, goalInstanceId: null,
    workspace, permission: i === 0 ? 'read_only' : 'workspace_auto', basis: 'workbench', goalTitle: 'Review a synthetic project',
  }]))));
  target = await startDaemon(env); hub = target;
  if (remote) {
    stub = createServer((req,res) => { if(req.url.includes('goal-configuration')) localRequests.push(req.url); res.writeHead(503, {'Content-Type':'application/json'}); res.end(JSON.stringify({ok:false,error:'Synthetic hub without Core'})); });
    await new Promise(resolve => stub.listen(0,'127.0.0.1',resolve));
    hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`}); await linkDaemon(hub,target,'fixture-node');
  }
  browser = await launchBrowser();
  for (const width of [1280,390]) {
    await control('reset'); const original = (await inspect()).configuration;
    const context = await browser.newContext({viewport:{width,height:844},colorScheme:width === 390 ? 'dark' : 'light'});
    try {
      const page = await context.newPage(); await openUi(page,hub);
      const choose = async name => { const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:name}); await tab.waitFor({state:'attached'}); if(!await tab.isVisible()) await page.locator('.menu-btn').click(); await tab.click(); };
      if(remote) await choose('fixture-node');
      const routed=[];page.on('request',r=>{if(r.url().includes('/goal-configuration'))routed.push(new URL(r.url()).pathname);});
      const beforeOpening=(await inspect()).calls.length;
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
      await page.locator('.goal-governance').waitFor();
      assert.equal((await inspect()).calls.length,beforeOpening,'collapsed policy makes no configuration request');
      if (process.env.LOOPX_REVIEW_BASELINE) {
        assert.equal(await page.getByText('PR 评审策略',{exact:true}).count(),0);
        if(process.env.LOOPX_REVIEW_SHOTS){await mkdir(process.env.LOOPX_REVIEW_SHOTS,{recursive:true});await page.screenshot({path:join(process.env.LOOPX_REVIEW_SHOTS,`before-${width}.png`),animations:'disabled'});}
        assert.deepEqual((await inspect()).configuration,original);console.log(`BASELINE ${width}: real Core policy exists, no Workbench editor`);continue;
      }
      const panel=page.locator('.goal-review-policy');
      const open=async()=>{await panel.locator('summary').click();await panel.getByText(/继承机器或能力默认值 · 等待 CI/).waitFor();};
      await open();
      const before=(await inspect()).calls.filter(c=>c.method==='POST').length;
      assert.equal(await panel.getByRole('button',{name:'为此 Goal 覆盖',exact:true}).count(),0);
      assert.equal(await panel.getByRole('button').filter({hasText:'中编辑策略'}).count(),1,'only the active same-Goal writable context is offered');
      await panel.getByRole('button',{name:'在 Project review work 中编辑策略',exact:true}).click();
      await open();
      const override=panel.getByRole('button',{name:'为此 Goal 覆盖',exact:true});await override.waitFor();
      const preview=panel.getByRole('button',{name:'预览更改',exact:true});
      const confirm=panel.getByRole('button',{name:'确认保存策略',exact:true});
      const reload=panel.getByRole('button',{name:'重新读取',exact:true});
      const draft=async()=>{await override.click();await panel.getByLabel('等待 CI',{exact:true}).uncheck();await panel.getByRole('button',{name:'反向评审',exact:true}).click();};
      const keyboardPreview=async()=>{await preview.focus();await page.keyboard.press('Enter');await confirm.waitFor();await page.keyboard.press('Tab');assert.ok(await confirm.evaluate(el=>el===document.activeElement));};
      await draft();
      if(process.env.LOOPX_REVIEW_SHOTS && width===1280){await mkdir(process.env.LOOPX_REVIEW_SHOTS,{recursive:true});await panel.scrollIntoViewIfNeeded();await page.screenshot({path:join(process.env.LOOPX_REVIEW_SHOTS,`policy-${width}.png`),animations:'disabled'});}
      await keyboardPreview();
      assert.deepEqual((await inspect()).configuration,original,'preview does not change policy');
      await panel.getByRole('button',{name:'继续编辑',exact:true}).click();await preview.waitFor();
      assert.ok(await panel.getByRole('button',{name:'恢复继承',exact:true}).evaluate(el=>el===document.activeElement));
      assert.equal(await panel.getByLabel('等待 CI',{exact:true}).isChecked(),false);
      await keyboardPreview();
      if(process.env.LOOPX_REVIEW_SHOTS && width===390){await mkdir(process.env.LOOPX_REVIEW_SHOTS,{recursive:true});await panel.scrollIntoViewIfNeeded();await page.screenshot({path:join(process.env.LOOPX_REVIEW_SHOTS,`policy-${width}.png`),animations:'disabled'});}
      assert.ok(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      await page.keyboard.press('Enter');await panel.getByText('已从同一机器重新读回策略。',{exact:true}).waitFor();
      assert.deepEqual((await inspect()).configuration,{...original,wait_for_ci:false,review_order:'reverse'});
      assert.ok(await panel.getByRole('button',{name:'恢复继承',exact:true}).isDisabled(), 'no clearing unrelated policy to restore inheritance');
      await control('simple');await reload.click();await override.waitFor();
      await panel.getByRole('button',{name:'恢复继承',exact:true}).click();await keyboardPreview();await confirm.click();await panel.getByText(/继承机器或能力默认值 · 等待 CI/).waitFor();
      assert.equal((await inspect()).configuration,null, 'a coupled-only override can be cleared atomically');
      await control('reset');await reload.click();await override.waitFor();
      await draft();await keyboardPreview();await control('conflict');await confirm.click();await panel.getByRole('alert').waitFor();
      assert.equal(await confirm.count(),0,'stale plan needs a fresh read');
      assert.equal((await inspect()).configuration.wait_for_ci,true);
      await control('reset');await reload.click();await override.waitFor();await draft();await keyboardPreview();
      await control('partial');await confirm.click();await panel.getByRole('alert').waitFor();
      assert.equal(await preview.count(),0);assert.equal(await panel.getByText('已从同一机器重新读回策略。',{exact:true}).count(),0);
      await control('reset');await reload.click();await override.waitFor();await draft();await keyboardPreview();
      // Hold a confirmed POST before Core. Remount cannot submit again or show old values as settled.
      let release;const gate=new Promise(resolve=>{release=resolve;});let entered;const started=new Promise(resolve=>{entered=resolve;});
      await page.route('**/goal-configuration/apply',async route=>{entered();await gate;await route.continue();},{times:1});
      await confirm.click();await started;
      const outer=page.getByRole('button',{name:'目标治理',exact:true});
      await outer.click();await panel.waitFor({state:'detached'});await outer.click();await panel.locator('summary').click();
      assert.equal(await confirm.count(),0);assert.ok(await reload.isDisabled());
      release();await page.waitForFunction(()=>!document.querySelector('.goal-review-policy button.ghost')?.disabled);
      await reload.click();await panel.getByText(/Goal 覆盖 · 仅用本地验证 · 反向评审/).waitFor();
      assert.deepEqual((await inspect()).configuration,{...original,wait_for_ci:false,review_order:'reverse'});
      await control('reset');await reload.click();await override.waitFor();await draft();await keyboardPreview();
      const priorWrites=(await inspect()).calls.filter(c=>c.path.endsWith('/apply')).length;
      await page.route('**/goal-configuration/apply',async route=>{await route.fetch();await route.abort('failed');},{times:1});
      await confirm.click();await panel.getByRole('alert').waitFor();
      assert.equal(await confirm.count(),0);assert.equal(await preview.count(),0);
      assert.deepEqual((await inspect()).configuration,{...original,wait_for_ci:false,review_order:'reverse'});
      await reload.click();await panel.getByText(/Goal 覆盖 · 仅用本地验证 · 反向评审/).waitFor();
      assert.equal((await inspect()).calls.filter(c=>c.path.endsWith('/apply')).length,priorWrites+1,'GET recovery never repeats POST');
      assert.ok((await inspect()).calls.filter(c=>c.method==='POST').length>before);
      if(remote){assert.ok(routed.every(path=>path.startsWith('/api/hosts/')));assert.deepEqual(localRequests,[]);}
      if(remote){
        // The real selector supersedes a held preview; no old confirmation can return.
        await control('reset');await reload.click();await override.waitFor();await draft();
        let releasePreview, previewReached, previewFinished;
        const held=new Promise(resolve=>{releasePreview=resolve;});
        const reached=new Promise(resolve=>{previewReached=resolve;});
        const finished=new Promise(resolve=>{previewFinished=resolve;});
        await page.route('**/goal-configuration/preview',async route=>{const response=await route.fetch();previewReached();await held;await route.fulfill({response});previewFinished();},{times:1});
        await preview.click();await reached;
        const writesBeforeSwitch=(await inspect()).calls.filter(c=>c.path.endsWith('/apply')).length;
        await page.goto(`${hub.base}/#/steward`);await choose('本机');
        releasePreview();await finished;assert.equal(await confirm.count(),0);
        await choose('fixture-node');await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=governance`);
        await open();await panel.getByRole('button',{name:'在 Project review work 中编辑策略',exact:true}).click();await open();await override.waitFor();
        assert.equal(await confirm.count(),0);assert.equal((await inspect()).calls.filter(c=>c.path.endsWith('/apply')).length,writesBeforeSwitch);
        assert.deepEqual(localRequests,[],'selecting an unavailable local Core never substitutes for relay policy');
      }
      if(remote && width===390){
        await target.stop();target=null;
        await page.waitForFunction(()=>!document.querySelector('.goal-review-policy'),{},{timeout:20000});
        assert.equal(await confirm.count(),0,'offline machine has no old editable policy');assert.deepEqual(localRequests,[]);
      }
      console.log(`PASS ${remote?'relay':'local'} ${width}: real Core preview/apply/readback, inheritance, preserved settings, conflict, partial/lost response and pending remount`);
    } finally {await context.close();}
  }
} finally {await browser?.close();if(hub && hub!==target)await hub.stop();await target?.stop();if(stub)await new Promise(resolve=>stub.close(resolve));await rm(data,{recursive:true,force:true});}
