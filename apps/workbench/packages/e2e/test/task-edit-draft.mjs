import assert from 'node:assert/strict';
import {readFile, mkdir} from 'node:fs/promises';
import {join} from 'node:path';
import {startDaemon, openUi, launchBrowser, api} from '../harness.mjs';
const {origin, goalId, todoId, otherTodoId} = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
let hub, browser;
try {
  hub = await startDaemon({LOOPX_WORKBENCH_LOOPX_CORE_URL: origin,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({agents: [{id:'pi', adapter:'pi', command:['fake-pi']}]})});
  const target = hub;
  const response = await api(target, '/api/threads', {method:'POST',body:JSON.stringify({agent:'pi',cwd:target.workdir,title:'Synthetic task work'})});
  assert.equal(response.status,201); const bound = await response.json();
  browser = await launchBrowser();
  for (const width of [1280,390]) for (const colorScheme of ['light','dark']) {
    const context = await browser.newContext({viewport:{width,height:844},colorScheme});
    const page = await context.newPage(); page.setDefaultTimeout(15000); const permission = 'workspace_auto';
    try {
      await page.route(/\/threads(?:\/[^/?]+)?(?:\?.*)?$/, async route => {
        const url = new URL(route.request().url()); url.pathname = url.pathname.replace(/^\/api\/hosts\/[^/]+\/proxy/,'/api');
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({response:res});
        const raw = await res.json();
        const enrich = item => item.id === bound.id ? {...item,loopx:{goalId,goalAgentId:'agent-alpha',permission,workspace:target.workdir,basis:'workbench',source:'fixture'},loopxInfo:{goalId,goalTitle:'Synthetic task editing',basis:'core',source:'fixture'}} : item;
        await route.fulfill({response:res,json:Array.isArray(raw)?raw.map(enrich):enrich(raw)});
      });
      let activityVersion = 0;
      await page.route('**/status.json*', async route => {
        const response = await route.fetch(); const body = await response.json();
        for (const goal of body.run_history?.goals ?? []) {
          if (goal.id === goalId) goal.updated_at = `2026-12-23T12:00:${String(activityVersion).padStart(2, '0')}Z`;
        }
        await route.fulfill({response, json:body});
      });
      await openUi(page,hub);
      const open = async () => {
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
        const task = page.locator(`[data-task-id="${todoId}"]`); await task.first().waitFor();
        await task.first().getByRole('button',{name:'详情',exact:true}).click();
        await page.getByText('任务详情',{exact:true}).waitFor();
        await page.getByText('负责人',{exact:true}).waitFor();
      };
      await open();
      const edit=page.getByRole('button',{name:'编辑任务',exact:true});
      await edit.click();
      const dialog=page.locator('.goal-task-edit'); const field=dialog.getByLabel('任务描述',{exact:true});
      await field.waitFor(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      const draft = 'Unsubmitted long requirement. '.repeat(20);
      await field.fill(draft);
      await dialog.getByRole('radio',{name:'P1',exact:true}).check();
      const refresh = async () => {
        let release, reached;
        const held = new Promise(resolve=>{release=resolve;});
        const arrived = new Promise(resolve=>{reached=resolve;});
        await page.route('**/api/chat/todo/detail?**',async route=>{
          const response=await route.fetch(); reached(); await held; await route.fulfill({response});
        },{times:1});
        activityVersion += 1;
        let timer;
        try { await Promise.race([arrived,new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('No same-task refresh')),30000);})]); }
        finally { clearTimeout(timer); }
        await dialog.waitFor({state:'detached'});
        release();
        await page.getByRole('button',{name:/^(编辑任务|恢复草稿)$/}).waitFor();
      };
      await refresh();
      await page.getByRole('button',{name:/^(编辑任务|恢复草稿)$/}).click();
      await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
      const restore=dialog.getByRole('button',{name:'使用此草稿',exact:true});
      if(await restore.count()) {
        if(process.env.LOOPX_TASK_EDIT_SHOTS) {
          await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true});
          await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,`draft-offer-${width}-${colorScheme}.png`)});
        }
        await restore.focus(); await page.keyboard.press('Enter');
        assert.ok(await field.evaluate(el=>el===document.activeElement),'restoring returns focus to the input');
      }
      assert.equal(await field.inputValue(),draft,'same-task refresh retains the unsubmitted draft');
      assert.equal(await dialog.getByRole('radio',{name:'P1',exact:true}).isChecked(),true);
      if(process.env.LOOPX_TASK_EDIT_SHOTS) {
        await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true});
        await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,`draft-${width}-${colorScheme}.png`)});
      }
      await refresh();
      await page.locator(`[data-task-id="${otherTodoId}"]`).first().getByRole('button',{name:'详情',exact:true}).click();
      await page.getByRole('button',{name:'编辑任务',exact:true}).click();
      await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),'Other requirement');
      assert.equal(await restore.count(),0);
      await dialog.getByRole('button',{name:'取消',exact:true}).click();
      await page.locator(`[data-task-id="${todoId}"]`).first().getByRole('button',{name:'详情',exact:true}).click();
      await page.getByRole('button',{name:'编辑任务',exact:true}).click();
      await page.waitForFunction(()=>!document.querySelector('.goal-task-edit fieldset').disabled);
      assert.equal(await field.inputValue(),'Original requirement','leaving the task discards its draft');
      assert.equal(await restore.count(),0);
      assert.equal((await inspect()).calls.filter(c=>c.method==='POST').length,0,'draft-only interaction sends no Core POST');
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      console.log(`PASS ${width}/${colorScheme}: same-task draft restore, task switch clears, no preview/apply`);
    } finally { await context.close(); }
  }
} finally { await browser?.close(); await hub?.stop(); }
