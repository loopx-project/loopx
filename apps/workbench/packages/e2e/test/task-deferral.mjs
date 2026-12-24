import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { startDaemon, openUi, launchBrowser, api, linkDaemon } from '../harness.mjs';
const { origin, goalId, todoIds, dependency, remote } = JSON.parse(await readFile(process.argv[2], 'utf8'));
const inspect = async () => (await fetch(origin + '/fixture/inspect')).json();
const writes = state => state.calls.filter(c => c.method === 'POST' && c.path.endsWith('/apply')).length;
const requests = state => state.calls.filter(c => c.method === 'POST').length;
let hub, node, stub, browser;
const fallback = [];
try {
  const web = process.env.LOOPX_DEFER_BASELINE ? { LOOPX_WORKBENCH_WEB_DIR: process.env.LOOPX_DEFER_BASELINE } : {};
  hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL: origin, ...web,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({agents: [{id:'pi', adapter:'pi', command:['fake-pi']}]}) });
  if (remote) {
    node = hub;
    stub = createServer((req, res) => { if (/todo\/detail|actions\//.test(req.url)) fallback.push(req.url); res.writeHead(503, {'Content-Type':'application/json'}); res.end(JSON.stringify({ok:false,error:'Synthetic unavailable Core'})); });
    await new Promise(resolve => stub.listen(0, '127.0.0.1', resolve));
    hub = await startDaemon({ LOOPX_WORKBENCH_LOOPX_CORE_URL:`http://127.0.0.1:${stub.address().port}`, ...web });
    await linkDaemon(hub, node, 'fixture-node');
  }
  const target = node ?? hub;
  const response = await api(target, '/api/threads', {method:'POST',body:JSON.stringify({agent:'pi',cwd:target.workdir,title:'Synthetic task work'})});
  assert.equal(response.status,201); const bound = await response.json();
  browser = await launchBrowser();
  for (const width of [1280,390]) {
    assert.ok((await fetch(origin+'/fixture/reset',{method:'POST'})).ok);
    const context = await browser.newContext({viewport:{width,height:844},colorScheme:width===390?'dark':'light',timezoneId:'Asia/Shanghai'});
    const page = await context.newPage(); page.setDefaultTimeout(15000); let permission = 'workspace_auto';
    try {
      await page.route(/\/threads(?:\/[^/?]+)?(?:\?.*)?$/, async route => {
        const url = new URL(route.request().url()); url.pathname = url.pathname.replace(/^\/api\/hosts\/[^/]+\/proxy/,'/api');
        if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(url.pathname)) return route.continue();
        const res = await route.fetch(); if (!res.ok()) return route.fulfill({response:res});
        const raw = await res.json();
        const enrich = item => item.id === bound.id ? {...item,loopx:{goalId,goalAgentId:'agent-alpha',permission,workspace:target.workdir,basis:'workbench',source:'fixture'},loopxInfo:{goalId,goalTitle:'Synthetic task deferral',basis:'core',source:'fixture'}} : item;
        await route.fulfill({response:res,json:Array.isArray(raw)?raw.map(enrich):enrich(raw)});
      });
      await openUi(page,hub);
      if(remote) {
        const tab=page.getByRole('tab',{includeHidden:true}).filter({hasText:'fixture-node'}); await tab.waitFor({state:'attached'});
        if(!await tab.isVisible()) await page.locator('.menu-btn').click();
        await tab.click();
      }
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
      const agentCard=page.locator(`[data-task-id="${dependency}"]`).first(); await agentCard.waitFor();
      const agentBefore=requests(await inspect());
      await agentCard.getByRole('button',{name:'延后',exact:true}).click();
      assert.equal(await agentCard.locator('input[type="date"]').count(),0,'Agent work keeps its existing condition entry');
      await agentCard.locator('[data-card-mutation="defer"]').getByRole('button',{name:'取消',exact:true}).click();
      assert.equal(requests(await inspect()),agentBefore);
      for (const [index, todoId] of todoIds.entries()) {
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
        const card=page.locator(`[data-task-id="${todoId}"]`).first(); await card.waitFor();
        let source=card;
        if(index===1) { await card.getByRole('button',{name:'详情',exact:true}).click(); source=page.locator('.goal-todo-inspector'); await source.getByText('负责人',{exact:true}).waitFor(); }
        await source.getByRole('button',{name:'延后',exact:true}).click();
        const editor=source.locator(index===1?'[data-inspector-action="defer"]':'[data-card-mutation="defer"]'); await editor.waitFor();
        const before=await inspect();
        await editor.getByRole('button',{name:'取消',exact:true}).click();
        assert.equal(requests(await inspect()), requests(before), 'opening and cancelling causes no preview or apply');
        await source.getByRole('button',{name:'延后',exact:true}).click();
        await editor.waitFor();
        const condition=editor.getByRole('combobox',{name:'恢复条件',exact:true});
        if(process.env.LOOPX_DEFER_BASELINE) {
          assert.equal(await editor.locator('input[type="date"]').count(),0,'old entry requires protocol text');
          await condition.fill('resume_at:2099-01-04T15:20:00+08:00');
        } else {
          assert.equal(await condition.inputValue(),`todo_done:${dependency}`,'keep existing dependency');
          await editor.getByRole('button',{name:'指定时间',exact:true}).click();
          await editor.getByLabel('恢复日期',{exact:true}).fill('2099-01-04');
          await editor.getByLabel('恢复时间',{exact:true}).fill('15:20');
          await editor.getByRole('button',{name:'其他恢复条件',exact:true}).click();
          assert.equal(await condition.inputValue(),`todo_done:${dependency}`);
          await editor.getByRole('button',{name:'指定时间',exact:true}).click();
          assert.equal(await editor.getByLabel('恢复时间',{exact:true}).inputValue(),'15:20');
          await editor.getByLabel('恢复时间',{exact:true}).fill('');
          await editor.getByRole('button',{name:'确认执行',exact:true}).click();
          assert.equal(requests(await inspect()),requests(before),'incomplete time cannot submit a stale condition');
          await editor.getByLabel('恢复时间',{exact:true}).fill('15:20');
          assert.ok((await editor.textContent()).includes('Asia/Shanghai'));
          assert.ok(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'editor does not overflow');
        }
        assert.equal(writes(await inspect()),writes(before),'editing is not saving');
        if(process.env.LOOPX_DEFER_SHOTS && !remote && index===0) {
          await mkdir(process.env.LOOPX_DEFER_SHOTS,{recursive:true});
          await card.evaluate(el=>el.scrollIntoView({block:'start'}));
          await page.screenshot({path:join(process.env.LOOPX_DEFER_SHOTS,`${process.env.LOOPX_DEFER_BASELINE?'before':'after'}-${width}.png`)});
        }
        const applied=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/apply'));
        const confirm=editor.getByRole('button',{name:'确认执行',exact:true}); await confirm.focus(); await page.keyboard.press('Enter');
        assert.ok((await applied).ok());
        const saved=(await inspect()).state.todos.find(t=>t.todo_id===todoId); assert.equal(saved.status,'deferred'); assert.equal(saved.resume_when,'resume_at:2099-01-04T07:20:00Z');
        assert.equal(writes(await inspect()),writes(before)+1,'one explicit confirmation, one apply');
        await page.reload();
        await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
        const current=page.locator(`[data-task-id="${todoId}"]`).first(); await current.waitFor();
        await current.getByRole('button',{name:'详情',exact:true}).click();
        await page.locator('.goal-todo-inspector').getByText('协议与校验详情',{exact:true}).click();
        await page.getByText('resume_at:2099-01-04T07:20:00Z',{exact:true}).waitFor();
        assert.equal(await page.locator('.goal-todo-inspector').getByRole('button',{name:'延后',exact:true}).count(),0,
          'saved deferred tasks retain Core resume/cancel actions rather than permitting a second defer');

      }
      permission='read_only';
      const beforeReadOnly=requests(await inspect());
      await page.reload();
      await page.goto(`${hub.base}/#/steward?goal=${encodeURIComponent(goalId)}&section=tasks`);
      const readonlyCard=page.locator(`[data-task-id="${todoIds[0]}"]`).first(); await readonlyCard.waitFor();
      await readonlyCard.getByRole('button',{name:'详情',exact:true}).click();
      await page.locator('.goal-todo-inspector').getByText('负责人',{exact:true}).waitFor();
      assert.equal(await page.locator('.goal-todo-inspector').getByRole('button',{name:'延后',exact:true}).count(),0);
      assert.equal(requests(await inspect()),beforeReadOnly);
    } catch (error) { console.error(await page.locator('body').innerText()); throw error; } finally { await context.close(); }
  }
  assert.deepEqual(fallback,[],'selected relay uses the same Core, without a local fallback');
} finally {
  await browser?.close(); if(node) await node.stop(); await hub?.stop(); if(stub) await new Promise(resolve=>stub.close(resolve));
}
