import assert from 'node:assert/strict';
import {readFile, mkdir} from 'node:fs/promises';
import {join} from 'node:path';
import {startDaemon, openUi, launchBrowser, api} from '../harness.mjs';
const {origin, goalId, todoId} = JSON.parse(await readFile(process.argv[2], 'utf8'));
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
      const preview=dialog.getByRole('button',{name:'预览修改',exact:true}); const confirm=dialog.getByRole('button',{name:'确认保存任务',exact:true});
      await field.waitFor(); await page.waitForFunction(() => !document.querySelector('.goal-task-edit fieldset').disabled);
      const before = (await inspect()).calls.filter(c=>c.method==='POST').length;
      for (const input of ['[P2] Updated', '  [P2] Updated', '[P1] Updated', '[P2] [P2] Updated']) {
        await field.fill(input);
        await dialog.getByRole('alert').filter({hasText:'请移除描述开头'}).waitFor();
        assert.equal(await field.inputValue(), input, 'the UI does not silently rewrite the draft');
        assert.equal(await dialog.getByRole('radio',{name:'P2',exact:true}).isChecked(), true);
        assert.equal(await preview.isDisabled(), true);
        assert.equal(await field.getAttribute('aria-invalid'), 'true');
        assert.equal(await field.getAttribute('aria-describedby'), 'task-edit-priority-hint');
        const hint = await dialog.locator('#task-edit-priority-hint').boundingBox();
        assert.ok(hint && hint.x >= 0 && hint.x + hint.width <= width, 'correction hint fits the viewport');
        assert.equal((await inspect()).calls.filter(c=>c.method==='POST').length, before, 'input correction does not issue a preview');
      }
      if (process.env.LOOPX_TASK_EDIT_SHOTS) {
        await mkdir(process.env.LOOPX_TASK_EDIT_SHOTS,{recursive:true});
        await page.screenshot({path:join(process.env.LOOPX_TASK_EDIT_SHOTS,`input-${width}-${colorScheme}.png`)});
      }
      const corrected = 'Updated requirement; discuss [P2] in the body';
      await field.fill(corrected);
      assert.equal(await dialog.getByRole('alert').count(),0);
      assert.equal(await preview.isEnabled(),true);
      await preview.focus(); await page.keyboard.press('Enter'); await confirm.waitFor();
      assert.equal(await field.inputValue(),corrected);
      assert.equal(await dialog.getByRole('radio',{name:'P2',exact:true}).isChecked(),true);
      const posts = (await inspect()).calls.filter(c=>c.method==='POST').slice(before);
      assert.equal(posts.length,1); assert.equal(posts[0].path,'/api/actions/preview');
      await dialog.getByRole('button',{name:'继续编辑',exact:true}).click();
      assert.equal(await field.inputValue(),corrected);
      assert.ok(await field.evaluate(el=>el===document.activeElement));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await dialog.getByRole('button',{name:'取消',exact:true}).click();
      assert.equal((await inspect()).calls.filter(c=>c.path.endsWith('/apply')).length,0);
      console.log(`PASS ${width}/${colorScheme}: visible prefix guidance, unchanged draft/P2, correction and keyboard preview; no apply`);
    } finally { await context.close(); }
  }
} finally { await browser?.close(); await hub?.stop(); }
