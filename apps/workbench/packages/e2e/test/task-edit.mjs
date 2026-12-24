import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {readFile, mkdir} from 'node:fs/promises';
import {join} from 'node:path';
import {startDaemon, openUi, launchBrowser, api, linkDaemon} from '../harness.mjs';
const {origin, goalId, todoId, remote} = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const row = state => state.state.todos.find(item => item.todo_id === todoId);
const writes = state => state.calls.filter(c => c.method === 'POST' && c.path.endsWith('/apply')).length;
let hub, node, stub, browser; const fallback = [];
try {
  hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL: origin,
    ...(process.env.LOOPX_TASK_EDIT_BASELINE ? {LOOPX_WORKBENCH_WEB_DIR: process.env.LOOPX_TASK_EDIT_BASELINE} : {}),
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({agents: [{id:'pi', adapter:'pi', command:['fake-pi']}]})});
  if (remote) {
    node = hub;
    stub = createServer((req, res) => { if (/todo\/detail|actions\//.test(req.url)) fallback.push(req.url); res.writeHead(503, {'Content-Type':'application/json'}); res.end(JSON.stringify({ok:false,error:'Synthetic unavailable Core'})); });
    await new Promise(resolve => stub.listen(0, '127.0.0.1', resolve));
    hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`, ...(process.env.LOOPX_TASK_EDIT_BASELINE ? {LOOPX_WORKBENCH_WEB_DIR:process.env.LOOPX_TASK_EDIT_BASELINE} : {})});
    await linkDaemon(hub, node, 'fixture-node');
  }
  const target = node ?? hub;
  const response = await api(target, '/api/threads', {method:'POST',body:JSON.stringify({agent:'pi',cwd:target.workdir,title:'Synthetic task work'})});
  assert.equal(response.status,201); const bound = await response.json();
  browser = await launchBrowser();
  for (const width of [1280,390]) {
    assert.ok((await fetch(origin+'/fixture/reset',{method:'POST'})).ok);
    const context = await browser.newContext({viewport:{width,height:844},colorScheme:width===390?'dark':'light'});
    const page = await context.newPage(); page.setDefaultTimeout(15000); let permission = 'workspace_auto';
    try {
      await page.route(/\/threads(?:\/[^/?]+)?(?:\?.*)?$/, async route => {
        const url = new URL(route.request().url()); url.pathname = url.pathname.replace(/^\/api\/hosts\/[^/]+\/proxy/,'/api');
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({response:res});
        const raw = await res.json();
        const enrich = item => item.id === bound.id ? {...item,loopx:{goalId,goalAgentId:'agent-alpha',permission,workspace:target.workdir,basis:'workbench',source:'fixture'},loopxInfo:{goalId,goalTitle:'Synthetic task editing',basis:'core',source:'fixture'}} : item;
        await route.fulfill({response:res,json:Array.isArray(raw)?raw.map(enrich):enrich(raw)});
      });
      await openUi(page,hub);
      const choose = async name => {
        const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:name}); await tab.waitFor({state:'attached'});
        if (!await tab.isVisible()) {
          if (await page.getByTestId('goal-detail-scrim').isVisible()) await page.getByTestId('goal-sidebar-close').click();
          await page.locator('.menu-btn').click();
        }
        await tab.click();
      };
      if(remote) await choose('fixture-node');
      const open = async () => {
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
        const task = page.locator(`[data-task-id="${todoId}"]`); await task.first().waitFor();
        await task.first().getByRole('button',{name:'详情',exact:true}).click();
        await page.getByText('任务详情',{exact:true}).waitFor();
        await page.getByText('负责人',{exact:true}).waitFor();
      };
      await open();
      const edit=page.getByRole('button',{name:'编辑任务',exact:true});
      if(process.env.LOOPX_TASK_EDIT_BASELINE) { assert.equal(await edit.count(),0); if(process.env.LOOPX_TASK_EDIT_SHOTS && !remote && width===1280) { await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true}); await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,'before.png')}); } console.log(`BASELINE ${width}: no edit action`); continue; }
      await edit.click();
      const dialog=page.locator('.goal-task-edit'); const field=dialog.getByLabel('任务描述',{exact:true});
      const preview=dialog.getByRole('button',{name:'预览修改',exact:true}); const confirm=dialog.getByRole('button',{name:'确认保存任务',exact:true});
      await field.waitFor(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      const before=await inspect(); assert.equal(await field.inputValue(),row(before).text.replace(/^\s*\[P[0-4]\]\s*/,''),'full original requirement');
      const replacement=await field.inputValue();
      assert.ok(replacement.length > 400, 'priority-only editing retains the complete long requirement');
      await field.fill(replacement); await dialog.getByRole('radio',{name:'P0',exact:true}).check();
      let cancelRelease, cancelArrived;
      const cancelHeld=new Promise(resolve=>{cancelRelease=resolve;}); const cancelReached=new Promise(resolve=>{cancelArrived=resolve;});
      await page.route('**/actions/preview',async route=>{const res=await route.fetch(); cancelArrived(); await cancelHeld; await route.fulfill({response:res});},{times:1});
      await preview.click(); await cancelReached; await dialog.getByRole('button',{name:'取消',exact:true}).click(); cancelRelease();
      await dialog.waitFor({state:'detached'}); assert.deepEqual((await inspect()).state,before.state);
      await edit.click(); await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await confirm.count(),0); await dialog.getByRole('radio',{name:'P0',exact:true}).check();
      await preview.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
      await page.waitForFunction(()=>document.activeElement===document.querySelector('.goal-task-edit h3'));
      for(let i=0;i<3;i++) await page.keyboard.press('Tab');
      assert.ok(await confirm.evaluate(el=>el===document.activeElement), 'natural Tab order reaches confirmation');
      if(process.env.LOOPX_TASK_EDIT_SHOTS && !remote) { await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true}); await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,`confirm-${width}.png`)}); }
      assert.deepEqual((await inspect()).state,before.state,'preview preserves canonical data');
      await dialog.getByRole('button',{name:'继续编辑',exact:true}).click(); assert.equal(await field.inputValue(),replacement); assert.ok(await field.evaluate(el=>el===document.activeElement));
      await preview.click(); await confirm.waitFor(); await confirm.focus(); await page.keyboard.press('Enter');
      await dialog.getByRole('status').waitFor(); const after=await inspect(); assert.equal(writes(after),writes(before)+1); assert.equal(row(after).priority,'P0'); assert.equal(row(after).text,`[P0] ${replacement}`);
      for(const colorScheme of ['light','dark']) {
        await page.emulateMedia({colorScheme}); assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        if(process.env.LOOPX_TASK_EDIT_SHOTS) { await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true}); await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,`${remote?'relay':'local'}-${width}-${colorScheme}.png`)}); }
      }
      await dialog.getByRole('button',{name:'关闭',exact:true}).click(); await edit.click();
      await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),replacement); await dialog.getByRole('radio',{name:'不指定',exact:true}).check();
      await preview.click(); await confirm.click(); await dialog.getByRole('status').waitFor(); assert.equal(row(await inspect()).priority,undefined); assert.equal(row(await inspect()).text,replacement);
      await dialog.getByRole('button',{name:'关闭',exact:true}).click(); await edit.click(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      await field.fill('Preview superseded by owner'); await preview.click(); await confirm.waitFor();
      assert.ok((await fetch(origin+'/fixture/conflict',{method:'POST'})).ok); await confirm.click(); await dialog.getByRole('alert').waitFor();
      assert.equal(row(await inspect()).text,'A newer owner requirement'); assert.equal(await confirm.count(),0);
      await dialog.getByRole('button',{name:'重新读取任务',exact:true}).click(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),'A newer owner requirement');
      await field.fill('Committed once despite a lost response'); await preview.click(); await confirm.waitFor();
      await page.route('**/actions/*/apply',async route=>{await route.fetch(); await route.abort('failed');},{times:1});
      const lostBefore=await inspect(); await confirm.click(); await dialog.getByRole('alert').waitFor();
      assert.equal(writes(await inspect()),writes(lostBefore)+1); assert.equal(await dialog.getByRole('status').count(),0);
      await dialog.getByRole('button',{name:'重新读取任务',exact:true}).click(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),'Committed once despite a lost response'); assert.equal(writes(await inspect()),writes(lostBefore)+1);
      // Pause a confirmed POST before Core. A new view waits for the same scoped
      // operation, then reads it; reopening never replays a write or preview.
      await field.fill(`Survives remount ${width}`); await preview.click(); await confirm.waitFor();
      let release, arrived;
      const held=new Promise(resolve=>{release=resolve;}); const reached=new Promise(resolve=>{arrived=resolve;});
      await page.route('**/actions/*/apply',async route=>{arrived(); await held; const res=await route.fetch(); await route.fulfill({response:res});},{times:1});
      const pendingBefore=await inspect(); await confirm.click(); await reached;
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=research`); await dialog.waitFor({state:'detached'}); await open(); await edit.click();
      assert.equal(await preview.isDisabled(),true); assert.equal(writes(await inspect()),writes(pendingBefore));
      release(); await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),`Survives remount ${width}`); assert.equal(writes(await inspect()),writes(pendingBefore)+1);
      assert.equal(await confirm.count(),0); await dialog.getByRole('button',{name:'取消',exact:true}).click();
      if(remote) {
        await edit.click(); await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
        await field.fill('A preview for the selected relay only');
        let releasePreview, previewArrived;
        const previewHeld=new Promise(resolve=>{releasePreview=resolve;}); const previewReached=new Promise(resolve=>{previewArrived=resolve;});
        await page.route('**/actions/preview',async route=>{const res=await route.fetch(); previewArrived(); await previewHeld; await route.fulfill({response:res});},{times:1});
        await preview.click(); await previewReached;
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=research`); await choose('本机'); releasePreview();
        assert.equal(await dialog.count(),0); await choose('fixture-node'); await open(); await edit.click();
        await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled); assert.equal(await confirm.count(),0);
        assert.equal(await field.inputValue(),`Survives remount ${width}`);
        await dialog.getByRole('button',{name:'取消',exact:true}).click();
        await page.route('**/hosts/*/proxy/loopx/api/chat/todo/detail*', route=>route.fulfill({status:503,json:{ok:false,error:'Synthetic node unavailable'}}),{times:1});
        await edit.click(); await dialog.getByRole('alert').waitFor(); assert.equal(await confirm.count(),0); assert.equal(await preview.count(),0);
        await dialog.getByRole('button',{name:'取消',exact:true}).click();
      }
      permission='read_only'; await page.reload(); await open(); assert.equal(await edit.count(),0,'read-only detail has no mutation entry');
      assert.deepEqual(fallback,[],'relay edits never fall back to the hub Core');
      console.log(`PASS ${remote?'relay':'local'} ${width}: preview/confirm/readback, priority clear, conflict, uncertain response, readonly`);
    } catch(error) { console.error(await page.evaluate(()=>({focused:document.activeElement?.outerHTML,hasFocus:document.hasFocus()}))); console.error((await page.locator('body').innerText()).slice(-10000)); throw error; }
    finally { await context.close(); }
  }
} finally { await browser?.close(); await hub?.stop(); if(node) await node.stop(); if(stub) await new Promise(resolve=>stub.close(resolve)); }
