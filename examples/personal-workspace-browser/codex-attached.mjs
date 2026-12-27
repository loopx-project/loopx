import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {resolve} from 'node:path';
import {createInterface} from 'node:readline';
import {readFile} from 'node:fs/promises';
import {repoRoot, outputDir} from './fixture.mjs';
import {openWorkspacePage} from './scenario-context.mjs';
import {testPythonCommand} from '../../scripts/test-python.mjs';
import { legacyDashboardRelpath } from "../legacy-dashboard-paths.mjs";

export async function runCodexAttached(browser) {
  if (process.platform === "win32") return; // Windows has no qualified Desktop follower transport.
  await runConversation(browser, false);
  await runConversation(browser, true);
}

async function scrollHistory(page, panel, direction) {
  const transcript = panel.locator('.attached-conversation-messages');
  await transcript.focus();
  await page.keyboard.press(direction > 0 ? 'End' : 'Home');
  await transcript.hover();
  await page.mouse.wheel(0, direction * 600);
}

async function expandActivity(record) {
  await record.waitFor({state:'attached'});
  const group = record.locator('xpath=ancestor::details[contains(@class,"attached-record-group")]');
  if (await group.count() && !await group.evaluate(node => node.open)) await group.locator(':scope > summary').click();
}

async function verifyReportFeedback(page) {
  const row = {todo_id: 'todo_review_example', title: 'Release review', status: 'open', bundle_sha256: 'a'.repeat(64),
    created_by: 'worker', bound_agent: 'worker', created_at: null, updated_at: null, completed_at: null, superseded_by: null};
  const unavailable = {...row, todo_id: 'todo_bound_review_example', title: 'Bound review', bundle_sha256: 'b'.repeat(64)};
  const rows = [unavailable, row];
  await page.route('**/api/chat/report-reviews**', route => {
    assert.equal(route.request().method(), 'GET');
    const path = new URL(route.request().url()).pathname;
    const detail = rows.find(edition => path.endsWith('/' + edition.todo_id));
    if (!detail) return route.fulfill({json: {ok: true, available: true, items: rows, total: rows.length, next_cursor: null}});
    const todo = {...detail, role: 'user', task_class: 'user_action', action_kind: 'review_periodic_report',
      capability_binding_ref: `periodic-report-review:r${detail.bundle_sha256}`, done: false, text: detail.title};
    return route.fulfill({json: {ok: true, goal_id: 'product-release', review: detail, todo,
      ...(detail === unavailable ? {source_session_id: 'c'.repeat(32), feedback_route: null} : {source_session_id: null}),
      generation_id: 'review-edition', document: {title: detail.title, generated_at: '2026-01-01T00:00:00Z'},
      artifacts: [{renderer_id: 'markdown_v0', content: detail.title, content_digest: detail.bundle_sha256}]}});
  });
  const nav = page.getByRole('navigation', {name: 'Goal 视图'});
  await nav.getByRole('button', {name: '成果', exact: true}).click();
  const reader = page.getByRole('region', {name: '审阅材料'});
  await reader.getByRole('button', {name: /Bound review/}).click();
  await reader.getByText('反馈会话暂不可用。请检查连接后刷新。', {exact: true}).waitFor();
  assert.equal(await reader.getByRole('button', {name: '提出反馈'}).count(), 0);
  await reader.getByRole('button', {name: '返回成果目录'}).click();
  await reader.getByRole('button', {name: /Release review/}).click();
  // The reader schedules focus after the report renders. Wait for that handoff
  // so Enter reaches the feedback button even on a busy browser.
  await reader.locator('[data-result-reader]:focus').waitFor();
  await reader.getByRole('button', {name: '提出反馈'}).press('Enter');
  const owner = page.getByRole('region', {name: 'Agent 工作会话'});
  const chooser = owner.getByRole('combobox', {name: '工作会话', exact: true});
  await chooser.waitFor();
  assert.equal(await chooser.inputValue(), '');
  assert.equal(new URL(page.url()).searchParams.get('workSession'), null);
  assert.equal(await owner.getByRole('textbox').count(), 0);
  const options = chooser.locator('option:not([disabled])');
  assert.equal(await options.count(), 1, 'Even the only available binding needs an explicit choice');
  const binding = await options.first().getAttribute('value');
  await page.evaluate(key => sessionStorage.setItem(key, 'Existing draft'), `loopx-attached-input:product-release:${binding}:draft`);
  await chooser.selectOption(binding);
  const draft = owner.getByRole('textbox');
  await page.waitForFunction(id => document.querySelector('.attached-composer-input textarea')?.value.includes(id), row.todo_id);
  assert.match(await draft.inputValue(), /^Existing draft\n/);
  assert.equal((await draft.inputValue()).split(row.todo_id).length, 2);
  assert.equal(new URL(page.url()).searchParams.get('workSession'), binding);
  assert.equal((await (await page.request.get(new URL('/fixture/inputs',page.url()).href)).json()).count, 0);
  await draft.fill('');
  await nav.getByRole('button', {name: '成果', exact: true}).click();
  await reader.getByRole('button', {name: '提出反馈'}).click();
  await chooser.waitFor();
  assert.equal(await chooser.inputValue(), '', 'A remembered choice cannot authorize the next feedback draft');
  await page.evaluate(() => sessionStorage.removeItem('loopx-attached-selection:product-release:worker'));
  await owner.getByRole('button', {name: '返回概览'}).click();
}

async function runConversation(browser, uncertain) {
  const fixturePath = resolve(repoRoot, 'examples/personal-workspace-browser/codex_attached_fixture.py');
  const python = testPythonCommand(`import runpy, sys\nsys.argv = [${JSON.stringify(fixturePath)}, ${JSON.stringify(uncertain ? '--uncertain' : '--confirmed')}]\nrunpy.run_path(${JSON.stringify(fixturePath)}, run_name="__main__")`, {repoRoot});
  const child = spawn(python.command, python.args, {cwd: repoRoot, env: process.env, stdio: ['ignore','pipe','pipe']});
  let stderr = '';
  child.stderr.on('data', value => {stderr += value;});
  const lines = createInterface({input: child.stdout});
  let context, timer;
  try {
    const [line] = await Promise.race([once(lines,'line'), once(child,'exit').then(() => {throw new Error(stderr);}), new Promise((_, reject) => {timer = setTimeout(() => reject(new Error('Native fixture did not start')), 30_000);})]);
    clearTimeout(timer);
    const {url} = JSON.parse(line);
    context = await openWorkspacePage(browser, url, {gotoWaitUntil: 'domcontentloaded', apiOptions: {fixturePort: new URL(url).port}, beforeGoto: async (api, page) => {
      api.transformStatus = fixture => {
        const directoryGoal = fixture.run_history.goals.find(goal => goal.id === 'product-release');
        directoryGoal.coordination = {registered_agents:['worker','other-worker','remote-worker'], thread_agent_bindings:[
          {agent_id:'worker',host_surface:'codex-app'}, {agent_id:'remote-worker',host_surface:'cursor'},
        ]};
        let goal = fixture.attention_queue.items.find(item => item.goal_id === 'product-release');
        if (!goal) {
          goal = {goal_id:'product-release',status:'active',waiting_on:'worker',severity:'info',recommended_action:'Review worker result',
            project_asset:{owner:'worker',gate:'none',next_action:'Review worker result',stop_condition:'Results reviewed'}};
          fixture.attention_queue.items.push(goal);
        }
        const todos = ['worker', 'other-worker'].map((owner, index) => ({index, done:false, status:'open', role:'agent', task_class:'advancement_task', todo_id:`owner-task-${index}`, text:`Review ${owner} result`, claimed_by:owner}));
        goal.agent_todos = {items:todos, open_count:2, total_count:2, done_count:0};
        goal.project_asset = {...goal.project_asset, agent_todos:{items:todos, open:2, done:0, total:2}};
      };
      // Unrelated Goal/status APIs use the public synthetic workspace. The
      // original-conversation route always reaches the real production owner.
      await page.route('**/api/chat/codex-attached**', route => route.continue());
      await page.route('**/api/chat/sessions?*managed_agent_id=*', route => route.continue());
    }});
    const {page} = context;
    await page.locator('.personal-goal-link').filter({hasText:'Product Release'}).click();
    if (!uncertain) {
      await verifyReportFeedback(page);
      await page.getByRole('navigation',{name:'Goal 视图'}).getByRole('button',{name:'概览',exact:true}).click();
      // Start with the owner of the work in view. Never choose another bound
      // Agent merely because the requested owner has no native conversation.
      const other = page.getByRole('button',{name:'与 other-worker 对话',exact:true});
      await other.click();
      const unavailable = page.getByRole('region',{name:'Agent 工作会话',exact:true});
      await unavailable.getByRole('button',{name:'尚无工作会话',exact:true}).click();
      await unavailable.getByText('此 Agent 尚无已绑定的工作会话。原 Goal 对话记录仍独立保留。',{exact:true}).waitFor();
      assert.equal(await unavailable.getByText('Original result',{exact:true}).count(),0);
      assert.equal(await unavailable.getByRole('textbox').count(),0);
      await page.goBack();
      await other.waitFor();
      assert.ok(await other.evaluate(node => node === document.activeElement));
      const entry = page.getByRole('button',{name:'与 worker 对话',exact:true});
      const owner = page.getByRole('region',{name:'Agent 工作会话',exact:true});
      // Recovery begins before a binding exists. Transient discovery failures
      // must not require another user action; a permission denial or an
      // unreadable success response must not spin.
      const faults = [
        {name:'network', abort:true},
        {name:'json-503', status:503, json:true},
        {name:'html-503', status:503, html:'<html><body>Service unavailable</body></html>'},
        {name:'empty-503', status:503, html:''},
        {name:'json-403', status:403, json:true, retryable:false},
        {name:'text-403', status:403, html:'Owner access is required', retryable:false},
        {name:'html-200', status:200, html:'<html><body>not the read API</body></html>', retryable:false},
      ];
      for (const fault of faults) {
        let failing = true, discoveryReads = 0;
        const discoveryFailure = async route => {
          const request = route.request();
          const endpoint = new URL(request.url());
          if (request.method() !== 'GET' || endpoint.searchParams.has('agent_id')) return route.continue();
          discoveryReads++;
          if (!failing) return route.continue();
          if (fault.abort) return route.abort('failed');
          return route.fulfill({status:fault.status,contentType:fault.json ? 'application/json' : 'text/html',
            body:fault.json ? JSON.stringify({ok:false,error:fault.status === 403 ? 'Owner access is required' : 'Temporary discovery outage'}) : fault.html});
        };
        await page.route('**/api/chat/codex-attached?*',discoveryFailure);
        await entry.click();
        await owner.getByRole('alert').waitFor();
        assert.equal(await owner.getByRole('textbox').count(),0);
        failing = false;
        if (fault.retryable === false) {
          const heldReads = discoveryReads;
          await page.waitForTimeout(1300);
          assert.equal(discoveryReads,heldReads,`${fault.name} does not retry automatically`);
          await owner.getByRole('button',{name:'重新连接',exact:true}).click();
        }
        // Name the response form on failure: a stuck page must say which fault
        // kept discovery from reaching the original binding.
        await owner.getByText('Original result',{exact:true}).waitFor()
          .catch(error => {throw new Error(`${fault.name} left discovery unrecovered: ${error.message}`);});
        assert.ok(discoveryReads >= 2,`${fault.name} recovery observes the original binding again`);
        assert.equal(new URL(page.url()).searchParams.get('workAgent'),'worker');
        assert.equal((await (await page.request.get(new URL('/fixture/inputs',url).href)).json()).count,0);
        await page.unroute('**/api/chat/codex-attached?*',discoveryFailure);
        await owner.getByRole('button',{name:'返回概览',exact:true}).click();
      }
      // A failure that begins after the response headers must still keep the
      // status they carried: a stalled 5xx body stays retryable, while a denied
      // 4xx body that drops mid-read must stay stopped. Playwright cannot stream
      // a partial body, so these two faults come from the HTTP fixture.
      for (const fault of [
        {name:'body-timeout-503', arm:'/fixture/discovery-body-timeout', retryable:true},
        {name:'body-drop-403', arm:'/fixture/discovery-body-drop', retryable:false},
      ]) {
        let discoveryReads = 0;
        const discoveryFailure = async route => {
          const request = route.request();
          const endpoint = new URL(request.url());
          if (request.method() !== 'GET' || endpoint.searchParams.has('agent_id')) return route.continue();
          discoveryReads++;
          return route.continue();
        };
        await page.request.post(new URL(fault.arm,url).href);
        await page.route('**/api/chat/codex-attached?*',discoveryFailure);
        await entry.click();
        await owner.getByRole('alert').waitFor();
        assert.equal(await owner.getByRole('textbox').count(),0);
        if (fault.retryable === false) {
          const heldReads = discoveryReads;
          await page.waitForTimeout(1300);
          assert.equal(discoveryReads,heldReads,`${fault.name} does not retry automatically`);
          await owner.getByRole('button',{name:'重新连接',exact:true}).click();
        }
        await owner.getByText('Original result',{exact:true}).waitFor()
          .catch(error => {throw new Error(`${fault.name} left discovery unrecovered: ${error.message}`);});
        assert.ok(discoveryReads >= 2,`${fault.name} recovery observes the original binding again`);
        assert.equal(new URL(page.url()).searchParams.get('workAgent'),'worker');
        assert.equal((await (await page.request.get(new URL('/fixture/inputs',url).href)).json()).count,0);
        await page.unroute('**/api/chat/codex-attached?*',discoveryFailure);
        await owner.getByRole('button',{name:'返回概览',exact:true}).click();
      }
      await entry.click();
      await owner.getByText('Original result',{exact:true}).waitFor();
      assert.equal(await owner.getByRole('combobox',{name:'查看 Agent'}).inputValue(),'worker', 'The owner was already selected by the entry');
      assert.equal(new URL(page.url()).searchParams.get('workAgent'),'worker');
      await page.reload();
      await owner.getByText('Original result',{exact:true}).waitFor();
      assert.equal((await (await page.request.get(new URL('/fixture/inputs',url).href)).json()).count,0);
      await owner.getByRole('textbox',{name:'回复 worker',exact:true}).fill('保留在 worker 的草稿');
      await page.reload();
      await owner.getByText('Original result',{exact:true}).waitFor();
      assert.equal(await owner.getByRole('textbox',{name:'回复 worker',exact:true}).inputValue(),'保留在 worker 的草稿');
      assert.equal(await page.getByRole('textbox',{name:'向 LoopX 发送消息',exact:true}).count(),0);
      assert.equal(await page.getByRole('combobox',{name:'选择 Chat Runtime',exact:true}).count(),0);
      await page.locator('.personal-goal-link').filter({hasText:'Research Monitor'}).click();
      assert.equal(new URL(page.url()).searchParams.has('workAgent'),false);
      assert.equal(await owner.count(),0);
      await page.goBack();
      await owner.getByText('Original result',{exact:true}).waitFor();
      assert.equal(await owner.getByRole('textbox',{name:'回复 worker',exact:true}).inputValue(),'保留在 worker 的草稿');
      await owner.getByRole('textbox',{name:'回复 worker',exact:true}).fill('');
      await owner.getByRole('combobox',{name:'查看 Agent'}).selectOption('remote-worker');
      await owner.getByRole('button',{name:'会话来源未接入',exact:true}).click();
      await owner.getByText('来源：cursor。此宿主的工作记录与回复尚未接入。',{exact:true}).waitFor();
      assert.equal(await owner.getByRole('textbox').count(),0);
      await page.screenshot({path:resolve(outputDir,'attached-agent-unsupported.png'),animations:'disabled'});
      await page.goBack();
      await owner.getByText('Original result',{exact:true}).waitFor();
      await page.goForward();
      await owner.getByRole('button',{name:'会话来源未接入',exact:true}).click();
      await owner.getByText('来源：cursor。此宿主的工作记录与回复尚未接入。',{exact:true}).waitFor();
      await owner.getByRole('button',{name:'返回概览',exact:true}).click();
      await entry.waitFor();
      const unknown = new URL(page.url()); unknown.searchParams.set('view','conversation'); unknown.searchParams.set('workAgent','missing-agent');
      await page.goto(unknown.href);
      await owner.getByText('此 Agent 不在当前 Goal 的已注册列表中，请选择列表中的 Agent。',{exact:true}).waitFor();
      assert.equal(await owner.getByRole('textbox').count(),0);
      await owner.getByRole('button',{name:'返回概览',exact:true}).click();
    }
    await page.getByRole('navigation',{name:'Goal 视图'}).getByRole('button',{name:'对话',exact:true}).click();
    const panel = page.getByRole('region', {name:'Agent 工作会话',exact:true});
    await page.screenshot({path:resolve(outputDir,'attached-codex-entry-desktop.png'),animations:'disabled'});
    await page.getByRole('button',{name:'Agent 工作记录',exact:true}).click();
    assert.equal(await panel.locator('.agent-work-directory button').count(),3);
    await panel.getByRole('button',{name:'worker',exact:true}).click();
    await panel.getByText('Original result',{exact:true}).waitFor();
    await panel.getByText('原会话可回复',{exact:true}).waitFor();
    const inputCount = async () => (await (await page.request.get(new URL('/fixture/inputs',url).href)).json()).count;
    const composer = panel.getByRole('textbox', {name:'回复 worker',exact:true});
    const send = panel.getByRole('button', {name:'发送到原会话',exact:true});
    // The original-host composer follows the same keyboard contract as Chat.
    // Composition confirmation must never become a native input operation.
    await composer.fill('输入法保留的草稿');
    await composer.dispatchEvent('compositionstart');
    await composer.dispatchEvent('keydown',{key:'Enter',keyCode:13,isComposing:false});
    await composer.dispatchEvent('compositionend');
    for (const key of [{key:'Enter',keyCode:13,isComposing:true}, {key:'Enter',keyCode:229,isComposing:false}, {key:'Enter',repeat:true}]) {
      await composer.dispatchEvent('keydown',key);
    }
    assert.equal(await inputCount(),0,'IME confirmation and held Enter never reach the native owner');
    assert.equal(await composer.inputValue(),'输入法保留的草稿');
    await composer.press('Shift+Enter');
    assert.equal(await composer.inputValue(),'输入法保留的草稿\n');
    assert.equal(await inputCount(),0,'Shift+Enter adds a line without submitting');
    await composer.fill('');
    if (!uncertain) {
      // One Agent may own several independent host conversations. Selection,
      // drafts, delayed reads and refresh must keep their exact original scope.
      await page.screenshot({path:resolve(outputDir,'agent-sessions-before-desktop.png'),animations:'disabled'});
      await page.setViewportSize({width:390,height:844});
      await page.screenshot({path:resolve(outputDir,'attached-composer-default-narrow.png'),animations:'disabled'});
      await page.setViewportSize({width:1440,height:900});
      await page.request.post(new URL('/fixture/second-conversation',url).href);
      // A fresh directory has no exact route selection. An existing exact URL
      // otherwise correctly keeps its original Session when another is added.
      const directoryUrl = new URL(page.url()); directoryUrl.searchParams.delete('workSession');
      await page.goto(directoryUrl.href);
      const sessions = panel.getByRole('combobox',{name:'工作会话',exact:true});
      await sessions.waitFor();
      assert.equal(await sessions.inputValue(),'','Multiple Sessions require an exact choice');
      assert.equal(await composer.count(),0,'No first-row fallback opens the wrong history');
      const choices = await sessions.locator('option').evaluateAll(options => options.map(option => option.value).filter(Boolean));
      assert.equal(choices.length,2);
      await sessions.selectOption(choices[0]);
      await panel.getByText('Original result',{exact:true}).waitFor();
      await composer.fill('第一条会话草稿');
      await sessions.selectOption(choices[1]);
      await panel.getByText('Result: Separate investigation',{exact:true}).waitFor();
      assert.equal(await panel.getByText('Original result',{exact:true}).count(),0);
      assert.equal(await composer.inputValue(),'');
      await composer.fill('第二条会话草稿');
      await page.reload();
      await panel.getByText('Result: Separate investigation',{exact:true}).waitFor();
      assert.equal(await sessions.inputValue(),choices[1]);
      assert.equal(await composer.inputValue(),'第二条会话草稿');
      await page.screenshot({path:resolve(outputDir,'agent-sessions-after-desktop.png'),animations:'disabled'});
      await page.setViewportSize({width:390,height:844});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1),false);
      await page.screenshot({path:resolve(outputDir,'agent-sessions-after-narrow.png'),animations:'disabled'});
      await page.setViewportSize({width:1440,height:900});
      let releaseRead, startedRead;
      const heldRead = new Promise(resolve => {releaseRead = resolve;});
      const readStarted = new Promise(resolve => {startedRead = resolve;});
      let held = false;
      const delayedSession = async route => {
        if (held || new URL(route.request().url()).searchParams.get('binding_ref') !== choices[0]) return route.continue();
        held = true;
        const response = await route.fetch(); startedRead(); await heldRead; await route.fulfill({response});
      };
      await page.route('**/api/chat/codex-attached?*',delayedSession);
      await sessions.selectOption(choices[0]);
      await readStarted;
      await sessions.selectOption(choices[1]);
      await panel.getByText('Result: Separate investigation',{exact:true}).waitFor();
      releaseRead();
      await page.unroute('**/api/chat/codex-attached?*',delayedSession);
      assert.equal(await panel.getByText('Original result',{exact:true}).count(),0);
      assert.equal(await composer.inputValue(),'第二条会话草稿');
      let omitAllSessions = false;
      const missingSelection = async route => {
        if (new URL(route.request().url()).searchParams.has('agent_id')) return route.continue();
        const response = await route.fetch(), value = await response.json();
        await route.fulfill({response,json:{...value,agents:omitAllSessions ? [] : value.agents.filter(row => row.binding_ref !== choices[1])}});
      };
      await page.route('**/api/chat/codex-attached?*',missingSelection);
      await page.reload();
      await sessions.waitFor();
      assert.equal(await sessions.inputValue(),'');
      assert.match(await sessions.locator('option:checked').innerText(),/原会话绑定已变更/);
      assert.equal(await composer.count(),0,'A stale saved choice never falls back to the sole other Session');
      const missingRetry = panel.getByRole('button',{name:'重新连接',exact:true});
      await missingRetry.waitFor();
      omitAllSessions = true;
      await missingRetry.click();
      await sessions.waitFor({state:'hidden'});
      await panel.getByText('正在连接原会话…',{exact:true}).waitFor({state:'hidden'});
      assert.equal(await missingRetry.count(),1,'Recovery remains available even with no alternative Sessions');
      assert.equal(await composer.count(),0);
      assert.equal(new URL(page.url()).searchParams.get('workSession'),choices[1]);
      await page.unroute('**/api/chat/codex-attached?*',missingSelection);
      await missingRetry.click();
      await panel.getByText('Result: Separate investigation',{exact:true}).waitFor();
      assert.equal(await composer.inputValue(),'第二条会话草稿');
      await sessions.selectOption(choices[0]);
      await panel.getByText('Original result',{exact:true}).waitFor();
      assert.equal(await composer.inputValue(),'第一条会话草稿');
      await composer.fill('');
      assert.equal(await inputCount(),0,'Reading and switching never start or replay host work');
      const live = panel.getByLabel('原宿主实时记录',{exact:true});
      const fixtureModel = 'codex-synthetic-attached-workspace-verification-model';
      const recordedModel = panel.getByText(`本轮模型 ${fixtureModel} · max`, {exact:true});
      const modelReads = [];
      const modelUrl = url => url.pathname === '/api/chat/codex-attached' && url.searchParams.get('turn_model') === '1';
      let releaseModelRead;
      const modelReadAllowed = new Promise(resolve => {releaseModelRead = resolve;});
      const transientModelFailure = async route => {
        modelReads.push(new URL(route.request().url()).search);
        if (modelReads.length === 1) {
          await route.fulfill({status:503, json:{ok:false,error:'Temporary model observation outage'}});
          return;
        }
        await modelReadAllowed;
        const response = await route.fetch();
        assert.equal(response.status(),200);
        const result = await response.json();
        assert.deepEqual(result.turn_model,{model:fixtureModel,reasoning_effort:'max'});
        await route.fulfill({response});
      };
      await page.route(modelUrl, transientModelFailure);
      await page.request.post(new URL('/fixture/live-start',url).href);
      const desktopViewport = page.viewportSize();
      try {
        await panel.getByText('本轮模型未读取',{exact:true}).waitFor();
        await panel.getByText('Original result',{exact:true}).waitFor();
        await page.setViewportSize({width:390,height:844});
        await page.screenshot({path:resolve(outputDir,'attached-codex-model-unavailable-narrow.png'),animations:'disabled'});
        releaseModelRead();
        await recordedModel.waitFor({timeout:10_000});
        assert.equal(modelReads.length,2,'A single temporary error retries once and then stops');
        assert.equal(new Set(modelReads).size,1,'The retry reads the same binding and rollout revision');
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
        await page.screenshot({path:resolve(outputDir,'attached-codex-model-recovered-narrow.png'),animations:'disabled'});
        await page.setViewportSize(desktopViewport);
        await page.screenshot({path:resolve(outputDir,'attached-codex-model-recovered-desktop.png'),animations:'disabled'});
      } finally {
        releaseModelRead();
        await page.unroute(modelUrl, transientModelFailure);
      }
      await live.getByText('原宿主实时草稿',{exact:true}).waitFor();
      const activeMarks = panel.getByRole('img',{name:'原宿主执行中',exact:true});
      assert.equal(await activeMarks.count(),2,'Only the observed current message and tool show activity');
      assert.equal(await panel.getByText('正在发生 · 原宿主实时观察',{exact:true}).count(),0);
      assert.equal(await live.getByText('正在执行 · verify_artifact',{exact:true}).count(),0);
      await page.screenshot({path:resolve(outputDir,'attached-codex-live-desktop.png')});
      await page.emulateMedia({reducedMotion:'reduce'});
      assert.equal(await activeMarks.first().evaluate(node => getComputedStyle(node,'::after').animationName),'none','Reduced motion retains the glyph without movement');
      await page.emulateMedia({reducedMotion:'no-preference'});
      assert.equal(await panel.getByText('HIDDEN REASONING MUST NOT APPEAR',{exact:true}).count(),0);
      await live.getByText('原宿主实时草稿',{exact:true}).click();
      assert.equal(await activeMarks.count(),0,'Reading freezes both content and activity treatment');
      await page.request.post(new URL('/fixture/live-update',url).href);
      await panel.getByText('正在回看历史 · 有新活动',{exact:true}).waitFor();
      assert.equal(await live.getByText('原宿主实时草稿',{exact:true}).count(),1,'History reading freezes live insertion too');
      assert.equal(await live.getByText('原宿主实时草稿，已持续更新。',{exact:true}).count(),0);
      await scrollHistory(page, panel, 1);
      await live.getByText('原宿主实时草稿，已持续更新。',{exact:true}).waitFor();
      assert.equal(await activeMarks.count(),2,'Returning to the tail restores the current observation');
      assert.equal(await inputCount(),0,'Observation never submits native input');
      await panel.getByRole('combobox',{name:'查看 Agent'}).selectOption('remote-worker');
      await panel.getByRole('button',{name:'会话来源未接入',exact:true}).click();
      await panel.getByText('来源：cursor。此宿主的工作记录与回复尚未接入。',{exact:true}).waitFor();
      assert.equal(await live.count(),0,'Changing the Agent removes the old live records');
      assert.equal(await recordedModel.count(),0,'Changing the Agent removes the old model observation');
      const readFollowEvents = async () => (await (await page.request.get(new URL('/fixture/following',url).href)).json()).events;
      // Await the backend read itself: an async waitForFunction predicate is a
      // truthy Promise, so it can finish before the old follower has stopped.
      for (let attempt = 0; attempt < 100 && (await readFollowEvents()).at(-1) !== false; attempt++) {
        await page.waitForTimeout(50);
      }
      assert.equal((await readFollowEvents()).at(-1),false,'Changing the Agent stops the old native follower before measuring the new one');
      await panel.getByRole('combobox',{name:'查看 Agent'}).selectOption('worker');
      await live.getByText('原宿主实时草稿，已持续更新。',{exact:true}).waitFor();
      assert.equal(await live.locator('article').count(),2,'A new baseline does not duplicate old live rows');
      // The other tail-return path must publish the buffered projection too.
      // Pin the subscription events so the newer draft can only come from the
      // buffer: a fresh follow replays the host snapshot and would decide
      // nothing about this path.
      await live.getByText('原宿主实时草稿，已持续更新。',{exact:true}).click();
      await page.request.post(new URL('/fixture/live-update',url).href);
      await panel.getByText('正在回看历史 · 有新活动',{exact:true}).waitFor();
      assert.equal(await live.getByText('原宿主实时草稿，已持续更新 2。',{exact:true}).count(),0,'History reading freezes the newer live draft');
      const followsBefore = (await readFollowEvents()).length;
      await scrollHistory(page, panel, 1);
      await live.getByText('原宿主实时草稿，已持续更新 2。',{exact:true}).waitFor({timeout: 3000});
      assert.equal((await readFollowEvents()).length,followsBefore,'Returning to the tail publishes the buffer instead of waiting for a new subscription');
      assert.equal(await live.getByText('原宿主实时草稿，已持续更新。',{exact:true}).count(),0,'Returning to the tail replaces the stale draft');
      assert.equal(await inputCount(),0,'Observation never submits native input');
      await page.request.post(new URL('/fixture/live-finish',url).href);
      await page.waitForFunction(() => !document.querySelector('[aria-label="原宿主实时记录"]'));
      assert.equal(await activeMarks.count(),0,'Completed work is never left animating');
      await panel.locator('.attached-conversation-messages').getByText('原宿主实时草稿，已持续更新。',{exact:true}).waitFor();
      await panel.getByText('原会话可回复',{exact:true}).waitFor();
      assert.equal(await recordedModel.count(),0,'A finished Turn no longer has an active model label');
      assert.equal(await inputCount(),0);
    }
    const sentOperations = [];
    page.on('request', request => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/chat/codex-attached') sentOperations.push(request.postDataJSON().operation_id);
    });
    if (uncertain) {
      const unrelatedRejection = async route => {
        const response = await route.fetch();
        assert.equal((await response.json()).status,'pending');
        // Even an explicit non-submission proof cannot clear another operation.
        await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({ok:false,error:'Unrelated operation rejected',input_not_submitted:true,operation_id:'different-operation'})});
      };
      await page.route('**/api/chat/codex-attached',unrelatedRejection);
      await composer.fill('核对一次投递，不要自动重发。');
      const submitted = page.waitForResponse(response => response.request().method() === 'POST' && new URL(response.url()).pathname === '/api/chat/codex-attached');
      await composer.press('Meta+Enter');
      await submitted;
      await page.unroute('**/api/chat/codex-attached',unrelatedRejection);
      await panel.getByText('投递尚未确认，请先在原 App 核对，不会自动重发。',{exact:false}).waitFor();
      assert.equal(await inputCount(),1);
      await page.reload();
      await panel.getByRole('button',{name:'重读投递回执',exact:true}).click();
      assert.equal(await composer.count(),0, 'Unconfirmed input must not expose another send');
      assert.equal(await inputCount(),1, 'Reload and receipt reads must not repeat the effect');
      assert.equal(sentOperations.length,1);
      await panel.getByRole('button',{name:'已核对，写下一条',exact:true}).waitFor();
      await page.screenshot({path:resolve(outputDir,'attached-codex-pending-desktop.png'),animations:'disabled'});
      let releaseReceipt;
      const holdReceipt = new Promise(resolve => {releaseReceipt = resolve;});
      let receiptStarted;
      const readingReceipt = new Promise(resolve => {receiptStarted = resolve;});
      await page.route('**/api/chat/codex-attached?*operation_id=*', async route => {
        const response = await route.fetch();
        receiptStarted();
        await holdReceipt;
        await route.fulfill({response});
      });
      await panel.getByRole('button',{name:'重读投递回执',exact:true}).click();
      await readingReceipt;
      await panel.getByRole('button',{name:'已核对，写下一条',exact:true}).click();
      await composer.fill('这是核对后新写的草稿。');
      const lateReceipt = page.waitForResponse(response => new URL(response.url()).searchParams.has('operation_id'));
      releaseReceipt();
      await lateReceipt;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await composer.inputValue({timeout:2000}),'这是核对后新写的草稿。', 'Late receipt reads must not revive a discarded operation');
      assert.equal(await inputCount(),1);
      return;
    }
    assert.equal((await (await page.request.get(new URL('/fixture/opened',url).href)).json()).count,0);
    const openOriginal = panel.getByRole('button',{name:'在 Codex App 中打开',exact:true});
    await page.request.post(new URL('/fixture/fail-open',url).href);
    await openOriginal.focus();
    await page.keyboard.press('Enter');
    await panel.getByRole('alert').filter({hasText:'Codex App could not be opened'}).waitFor();
    await page.screenshot({path:resolve(outputDir,'attached-codex-open-error-desktop.png'),animations:'disabled'});
    assert.equal((await (await page.request.get(new URL('/fixture/opened',url).href)).json()).count,0);
    await openOriginal.click();
    await panel.getByText('已请求打开原会话，请在 Codex App 中查看。',{exact:true}).waitFor();
    assert.equal((await (await page.request.get(new URL('/fixture/opened',url).href)).json()).count,1);
    assert.equal(await panel.getByRole('alert').count(),0);
    assert.equal(await panel.locator('a[href^="codex:"]').count(),0);
    assert.equal(await panel.evaluate(node => node.contains(document.activeElement)), true);
    await panel.getByRole('button',{name:'返回概览',exact:true}).click();
    assert.equal(await panel.isVisible(), false);
    await page.goBack();
    await panel.getByText('Original result',{exact:true}).waitFor();
    await page.request.post(new URL('/fixture/append',url).href);
    await panel.getByText('原 Agent 的新结果：已保留原会话。',{exact:true}).waitFor();
    await panel.getByLabel('回复 worker',{exact:true}).fill('请沿用当前原会话补充验证。');
    // Two keydowns in one browser task must share one in-flight submission.
    await composer.evaluate(node => {
      for (const metaKey of [false,true]) node.dispatchEvent(new KeyboardEvent('keydown',{
        key:'Enter',code:'Enter',bubbles:true,cancelable:true,metaKey,
      }));
    });
    await panel.getByText('已由原 App 接纳；等待 Agent 结果。',{exact:false}).waitFor();
    await panel.locator('.attached-conversation-messages').getByText('请沿用当前原会话补充验证。',{exact:true}).waitFor();
    assert.equal(await composer.count(),1, 'A confirmed reply must leave the next composer available');
    assert.equal(await composer.inputValue(),'');
    assert.equal(await inputCount(),1,'Enter submits exactly once through the real original-host owner');
    const keyboardHelp = panel.getByRole('button',{name:'回复快捷键',exact:true});
    await keyboardHelp.focus();
    await page.getByRole('tooltip').filter({hasText:'Shift+Enter'}).waitFor();
    assert.equal(await inputCount(),1,'Reading keyboard help has no native effect');
    await page.screenshot({path:resolve(outputDir,'attached-composer-help-desktop.png'),animations:'disabled'});
    await page.keyboard.press('Escape');
    assert.ok(await keyboardHelp.evaluate(node => node === document.activeElement));
    const sourceHelp = panel.getByRole('button',{name:'原会话来源与更新',exact:true});
    await sourceHelp.hover();
    const sourcePopover = page.getByRole('tooltip').filter({hasText:'实时内容来自原宿主'});
    await sourcePopover.hover();
    assert.equal(await sourcePopover.isVisible(),true,'Pointer can enter source help without losing it');
    await page.keyboard.press('Escape');
    // A recovery-storage failure must stop the keyboard operation before POST.
    await composer.fill('恢复记录失败时保留这份草稿');
    await page.evaluate(() => {
      window.__attachedOriginalSetItem = Storage.prototype.setItem;
      Storage.prototype.setItem = function(key,value) {
        if (this === sessionStorage && key.startsWith('loopx-attached-input:') && !key.endsWith(':draft')) throw new DOMException('Synthetic recovery storage failure','QuotaExceededError');
        return window.__attachedOriginalSetItem.call(this,key,value);
      };
    });
    await composer.press('Enter');
    await panel.getByRole('alert').filter({hasText:'无法保存回复回执，未发送。'}).waitFor();
    assert.equal(await inputCount(),1,'Recovery storage refusal creates no native input');
    assert.equal(await composer.inputValue(),'恢复记录失败时保留这份草稿');
    await page.evaluate(() => {Storage.prototype.setItem = window.__attachedOriginalSetItem; delete window.__attachedOriginalSetItem;});
    await panel.getByRole('alert').waitFor({state:'hidden'});
    await composer.fill('');
    assert.equal(await panel.getByRole('button',{name:'已核对，写下一条',exact:true}).count(),0);
    await page.reload();
    await panel.getByText('已由原 App 接纳；等待 Agent 结果。',{exact:false}).waitFor();
    assert.equal(await composer.inputValue(),'', 'Reload must not turn a confirmed message back into a draft');
    assert.equal(await inputCount(),1, 'Reload must not submit anything');
    await page.screenshot({path:resolve(outputDir,'attached-codex-conversation-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    await page.emulateMedia({reducedMotion:'reduce'});
    await panel.getByRole('heading',{name:'工作记录',exact:true}).scrollIntoViewIfNeeded();
    assert.ok(await panel.boundingBox());
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
    await page.screenshot({path:resolve(outputDir,'attached-codex-conversation-phone.png'),animations:'disabled'});
    await keyboardHelp.click();
    const keyboardPopover = page.getByRole('tooltip').filter({hasText:'Shift+Enter'});
    await keyboardPopover.waitFor();
    const helpBounds = await keyboardPopover.boundingBox();
    assert.ok(helpBounds.x >= 0 && helpBounds.x + helpBounds.width <= 390);
    await page.screenshot({path:resolve(outputDir,'attached-composer-help-narrow.png'),animations:'disabled'});
    await page.keyboard.press('Escape');
    // The host may become busy between the idle snapshot and the explicit send.
    const busyRace = async route => {
      await page.request.post(new URL('/fixture/busy',url).href);
      const response = await route.fetch();
      const rejected = await response.json();
      assert.equal(response.status(),409);
      assert.equal(rejected.input_not_submitted,true);
      assert.equal(rejected.operation_id,route.request().postDataJSON().operation_id);
      await route.fulfill({response});
    };
    await page.route('**/api/chat/codex-attached',busyRace);
    await composer.fill('继续检查这份结果。');
    await send.click();
    await panel.getByText('Agent 正在忙碌或状态尚未确认；消息未发送，草稿已保留。',{exact:true}).waitFor();
    await page.unroute('**/api/chat/codex-attached',busyRace);
    assert.equal(await inputCount(),1, 'A pre-dispatch rejection creates no native input');
    assert.equal(await composer.inputValue(),'继续检查这份结果。');
    assert.equal(await panel.getByRole('button',{name:'已核对，写下一条',exact:true}).count(),0);
    assert.equal(await page.evaluate(() => Object.keys(sessionStorage).filter(key => key.startsWith('loopx-attached-input:') && !key.endsWith(':draft')).length),0);
    await page.screenshot({path:resolve(outputDir,'attached-codex-busy-recovery-phone.png'),animations:'disabled'});
    await page.reload();
    await panel.getByText('原会话有未结束执行；可在原 App 中追加输入',{exact:true}).waitFor();
    assert.equal(await composer.inputValue(),'继续检查这份结果。', 'Rejected input remains a draft across reload');
    assert.equal(await inputCount(),1, 'Reload must not retry the rejected input');
    assert.equal(await send.isDisabled(),true, 'Keeping the composer must not bypass host activity');
    await composer.press('Meta+Enter');
    await panel.getByText('此连接不支持调整本轮；草稿已保留。',{exact:true}).waitFor();
    await composer.press('Enter');
    await panel.getByText('原会话当前不能接收回复；草稿已保留。',{exact:true}).waitFor();
    assert.equal(await composer.inputValue(),'继续检查这份结果。');
    assert.equal(await inputCount(),1,'Busy keyboard actions cannot bypass original-host admission');
    await page.request.post(new URL('/fixture/append',url).href);
    await panel.getByText('原会话可回复',{exact:true}).waitFor();
    await send.focus();
    await page.keyboard.press('Enter');
    await panel.getByText('已由原 App 接纳；等待 Agent 结果。',{exact:false}).waitFor();
    assert.equal(await inputCount(),2);
    assert.equal(sentOperations.length,3);
    assert.equal(new Set(sentOperations).size,3, 'Each explicit new reply needs its own operation');
    assert.equal(await composer.inputValue(),'');
    let receiptReadUnavailable = true;
    await page.route('**/api/chat/codex-attached**', async route => {
      if (new URL(route.request().url()).pathname !== '/api/chat/codex-attached') return route.continue();
      if (receiptReadUnavailable && new URL(route.request().url()).searchParams.has('operation_id')) return route.abort('failed');
      if (route.request().method() !== 'POST') return route.continue();
      const response = await route.fetch();
      assert.equal((await response.json()).status, 'delivered');
      // The original owner and receipt store accepted the input, but the
      // browser lost the HTTP acknowledgement. Recovery must only read it.
      await route.abort('failed');
    });
    await composer.fill('响应丢失后沿用原回执恢复。');
    const lostResponse = page.waitForEvent('requestfailed', request => request.method() === 'POST');
    await send.click();
    await lostResponse;
    assert.equal(await inputCount(),3);
    assert.equal(await page.evaluate(() => JSON.parse(Object.entries(sessionStorage).find(([key]) => key.startsWith('loopx-attached-input:') && !key.endsWith(':draft'))[1]).status),'pending');
    receiptReadUnavailable = false;
    await page.reload();
    await panel.getByText('已由原 App 接纳；等待 Agent 结果。',{exact:false}).waitFor({timeout:5000});
    assert.equal(await composer.inputValue(),'');
    assert.equal(await inputCount(),3, 'Automatic recovery must not submit another input');
    assert.equal(sentOperations.length,4);
    await composer.fill('本页也自动读取成功回执。');
    await send.click();
    await panel.getByText('已由原 App 接纳；等待 Agent 结果。',{exact:false}).waitFor();
    assert.equal(await composer.inputValue(),'');
    assert.equal(await inputCount(),4, 'In-page recovery must only read the receipt');
    assert.equal(new Set(sentOperations).size,5);
    await page.setViewportSize({width:1512,height:982});
    await page.getByRole('navigation',{name:'Goal 视图'}).getByRole('button',{name:'概览',exact:true}).click();
    await page.getByRole('button',{name:'与 worker 对话',exact:true}).click();
    const direct = page.getByRole('region',{name:'Agent 工作会话',exact:true});
    await direct.getByText('原会话可回复',{exact:true}).waitFor();
    await direct.getByRole('textbox',{name:'回复 worker',exact:true}).fill('从负责人的工作直接追问。');
    await direct.getByRole('button',{name:'发送到原会话',exact:true}).click();
    await direct.locator('.attached-conversation-messages').getByText('从负责人的工作直接追问。',{exact:true}).waitFor();
    assert.equal(await inputCount(),5);
    assert.equal(new Set(sentOperations).size,6);
    assert.equal(await direct.getByRole('textbox',{name:'回复 worker',exact:true}).inputValue(),'');
    await page.screenshot({path:resolve(outputDir,'attached-codex-owner-conversation.png'),animations:'disabled'});
    // Keep the real display state intact through the production attached
    // reader, HTTP detail pages and rendered tool record. Host execution is a
    // disposable protocol peer, not the original benchmark/model conversation.
    const benchmarkReference = JSON.parse(await readFile(resolve(repoRoot,
      `${legacyDashboardRelpath(repoRoot)}/src/data/fixtures/edgebench-grid-context-on-20261103-history.json`), 'utf8'));
    await page.request.post(new URL('/fixture/work-records',url).href);
    await direct.getByText('工作结果已返回。',{exact:true}).waitFor();
    const toolResult = direct.locator('article[data-role="tool"]').filter({hasText:'工具结果'});
    await expandActivity(toolResult);
    await toolResult.locator('summary').click();
    const recordId = await toolResult.getAttribute('data-record-id');
    const readMore = toolResult.getByRole('button',{name:'继续读取完整内容',exact:true});
    const prefix = await toolResult.locator('pre').textContent();
    const detailRequests = [];
    const observeDetail = request => {
      const target = new URL(request.url());
      if (target.pathname === '/api/chat/codex-attached' && target.searchParams.get('entry_id') === recordId) {
        detailRequests.push(target.search);
      }
    };
    page.on('request', observeDetail);
    await page.request.post(new URL('/fixture/content-body-denied',url).href);
    await readMore.click();
    await toolResult.getByRole('alert').waitFor();
    assert.equal(await toolResult.locator('pre').textContent(), prefix);
    assert.equal(detailRequests.length, 1, 'A denied detail read must not retry when its body is lost');
    for (const [boundary, reopenImmediately] of [['record', false], ['activity', false], ['record', true], ['activity', true]]) {
      const before = detailRequests.length;
      await page.request.post(new URL('/fixture/content-body-hold',url).href);
      const headers = page.waitForResponse(response => {
        const target = new URL(response.url());
        return target.pathname === '/api/chat/codex-attached' && target.searchParams.get('entry_id') === recordId;
      });
      await readMore.click();
      const pending = await headers;
      assert.equal(pending.status(), 200, 'The original read has received its success headers');
      const requestCanceled = page.waitForEvent('requestfailed', request => request === pending.request());
      const disclosure = boundary === 'record' ? toolResult.locator(':scope > details') :
        toolResult.locator('xpath=ancestor::details[contains(@class,"attached-record-group")]');
      const summary = disclosure.locator(':scope > summary');
      if (reopenImmediately) {
        await disclosure.evaluate(node => {
          node.open = false;
          node.open = true;
        });
      } else {
        await summary.press('Enter');
        assert.equal(await disclosure.evaluate(node => node.open), false);
      }
      await page.request.post(new URL('/fixture/content-body-release',url).href);
      assert.match((await requestCanceled).failure()?.errorText ?? '', /ERR_ABORTED/);
      if (!reopenImmediately) await summary.press('Enter');
      await readMore.waitFor();
      assert.equal(await readMore.isEnabled(), true, 'Reopening permits an explicit read at the retained position');
      assert.equal(detailRequests.length, before + 1, `Closing ${boundary} prevents a hidden retry`);
      assert.equal(await toolResult.locator('pre').textContent(), prefix, 'A cancelled page cannot replace the retained prefix');
      assert.equal(await toolResult.getByRole('alert').count(), 0);
    }
    await page.request.post(new URL('/fixture/content-body-drop',url).href);
    await readMore.click();
    await page.waitForFunction(({id, previous}) => {
      const text = document.querySelector(`article[data-record-id="${CSS.escape(id)}"] pre`)?.textContent;
      return text != null && text !== previous;
    }, {id: recordId, previous: prefix});
    assert.equal(detailRequests.length, 7, 'A dropped success body recovers with one read after the explicit click');
    assert.equal(new Set(detailRequests).size, 1, 'All three requests keep the original binding, record and offset');
    assert.equal(await toolResult.getByRole('alert').count(), 0);
    page.off('request', observeDetail);
    let detailPages = 1;
    while (await toolResult.getByRole('button',{name:'继续读取完整内容',exact:true}).count()) {
      const before = await toolResult.locator('pre').textContent();
      await toolResult.getByRole('button',{name:'继续读取完整内容',exact:true}).click();
      await page.waitForFunction(({id, previous}) => {
        const text = document.querySelector(`article[data-record-id="${CSS.escape(id)}"] pre`)?.textContent;
        return text != null && text !== previous;
      }, {id: recordId, previous: before});
      await toolResult.getByRole('button',{name:'正在读取…',exact:true}).waitFor({state:'hidden'});
      assert.ok(++detailPages <= 32, 'The bounded reference must finish reading');
    }
    assert.equal(await toolResult.getByRole('button',{name:'继续读取完整内容',exact:true}).count(),0);
    // Unicode detail offsets must count source characters, not JS UTF-16 units.
    const body = await toolResult.locator('pre').textContent();
    assert.ok(body.startsWith('🧭\n'));
    assert.deepEqual(JSON.parse(body.slice('🧭\n'.length)), benchmarkReference,
      'Every real observation, original wording, negative/unknown result and provenance survives native paging');
    assert.equal(await inputCount(), 5, 'Recovering original content never submits a native reply');
    await page.screenshot({path:resolve(outputDir,'attached-codex-benchmark-detail-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.locator('body').evaluate(node => node.scrollWidth <= innerWidth + 1));
    await page.screenshot({path:resolve(outputDir,'attached-codex-benchmark-detail-narrow.png'),animations:'disabled'});
    await page.setViewportSize({width:1512,height:982});
    await toolResult.locator('summary').click();
    await toolResult.locator('xpath=ancestor::details[contains(@class,"attached-record-group")]').locator(':scope > summary').click();
    await page.screenshot({path:resolve(outputDir,'attached-codex-work-timeline.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    const connection = direct.locator('.attached-connection-status');
    assert.ok(await connection.getByRole('status').isVisible(), 'The native reply or unknown state stays visible');
    await connection.getByRole('button',{name:'在 Codex App 中打开',exact:true}).focus();
    assert.ok(await connection.getByRole('button',{name:'在 Codex App 中打开',exact:true})
      .evaluate(node => document.activeElement === node), 'The compact original-App action remains keyboard reachable');
    assert.ok(await page.locator('body').evaluate(node => node.scrollWidth <= innerWidth + 1));
    await page.screenshot({path:resolve(outputDir,'attached-codex-work-timeline-narrow.png'),animations:'disabled'});
    await page.setViewportSize({width:1512,height:982});
    await scrollHistory(page, direct, 1);
    await direct.getByText('工作结果已返回。',{exact:true}).waitFor();
    assert.equal(await direct.getByRole('button',{name:/^(读取更早的消息|较新记录|回到最新)$/}).count(),0,'History needs no pagination controls');
    await page.request.post(new URL('/fixture/burst',url).href);
    await direct.getByText('Activity 329',{exact:true}).waitFor();
    assert.ok(await direct.locator('article').count() <= 300, 'The visible history is bounded without making older records unreachable');
    await scrollHistory(page, direct, -1);
    await direct.getByText('Original request',{exact:true}).waitFor();
    assert.equal(await inputCount(),5, 'History and tool details never execute another input');
    await page.request.post(new URL('/fixture/append',url).href);
    await direct.getByText('正在回看历史 · 有新活动',{exact:true}).waitFor();
    await scrollHistory(page, direct, 1);
    await direct.getByText('Activity 329',{exact:true}).waitFor();
    // Following history remains continuous across multi-megabyte invisible metadata.
    await page.reload();
    await direct.getByText('Activity 329',{exact:true}).waitFor();
    await page.request.post(new URL('/fixture/metadata-gap',url).href);
    await page.request.post(new URL('/fixture/tool-envelope',url).href);
    const envelope = direct.locator('article[data-role="tool"]').filter({hasText:'退出码 1'});
    const foldedWarning = direct.locator('.attached-record-group > summary').filter({hasText:'1 条结果含非零退出码'});
    await foldedWarning.waitFor();
    assert.equal(await foldedWarning.locator('..').evaluate(node => node.open),false,
      'A saved nonzero exit code remains visible before opening routine activity');
    await expandActivity(envelope);
    await envelope.locator('summary').first().focus();
    await page.keyboard.press('Enter');
    assert.equal(await envelope.locator('details').first().evaluate(node => node.open),true,'Keyboard expansion retains the original record');
    await envelope.getByText('Readable shell result\nSecond line',{exact:true}).waitFor();
    assert.equal(await envelope.locator('pre').first().textContent(),'Readable shell result\nSecond line');
    await envelope.getByText('原始记录字段',{exact:true}).click();
    assert.match(await envelope.locator('.attached-tool-source pre').textContent(), /synthetic/);
    assert.equal(await inputCount(),5);
    await page.screenshot({path:resolve(outputDir,'attached-codex-tool-readable.png'),animations:'disabled'});
    // Reopening at an invisible tail finds prior visible work without an empty
    // page/another click. Reading older crosses the same gap in one action.
    await page.request.post(new URL('/fixture/metadata-gap',url).href);
    await page.reload();
    await panel.getByRole('textbox',{name:'回复 worker',exact:true}).waitFor();
    await panel.locator('.attached-record-group > summary').first().waitFor();
    await scrollHistory(page, panel, -1);
    await panel.getByText('Activity 329',{exact:true}).waitFor();
    assert.equal(await send.isDisabled(),true, 'History readback must not infer idle from old events outside the observer window');
    // A pending invisible window must not keep scanning or reinsert the old
    // Agent's content after navigation away. Hold the real backend response.
    let releaseWindow, windowStarted;
    const heldWindow = new Promise(resolve => {releaseWindow = resolve;});
    const windowRead = new Promise(resolve => {windowStarted = resolve;});
    let historyReads = 0;
    const delayedWindow = async route => {
      const query = new URL(route.request().url()).searchParams;
      if (query.get('agent_id') !== 'worker' || query.has('operation_id')) return route.continue();
      historyReads++;
      const response = await route.fetch();
      const value = await response.json();
      if (value.messages?.length === 0 && value.before) {windowStarted(); await heldWindow;}
      await route.fulfill({response});
    };
    await page.route('**/api/chat/codex-attached?*',delayedWindow);
    await page.reload();
    await windowRead;
    await panel.getByRole('combobox',{name:'查看 Agent'}).selectOption('other-worker');
    await panel.getByRole('button',{name:'尚无工作会话',exact:true}).click();
    await panel.getByText('此 Agent 尚无已绑定的工作会话。原 Goal 对话记录仍独立保留。',{exact:true}).waitFor();
    const lateWindow = page.waitForResponse(response => new URL(response.url()).searchParams.get('agent_id') === 'worker');
    releaseWindow(); await lateWindow;
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(historyReads,1, 'Switching Agent cancels the remaining empty-window chain');
    assert.equal(await panel.locator('article').count(),0);
    await page.unroute('**/api/chat/codex-attached?*',delayedWindow);
    await panel.getByRole('combobox',{name:'查看 Agent'}).selectOption('worker');
    await panel.locator('.attached-record-group > summary').first().waitFor();
    // A long, tool-heavy turn remains a conversation, not 400 default rows.
    // The real source cursor must cross the page boundary without moving the
    // compact work summary the reader is looking at.
    await page.request.post(new URL('/fixture/tool-heavy',url).href);
    const longDialogue = panel.locator('article[data-role="assistant"]').filter({hasText:'LONG DIALOGUE END'});
    await longDialogue.waitFor();
    await page.reload();
    await longDialogue.waitFor();
    assert.equal(await longDialogue.locator('details').count(),0,'Long dialogue is not hidden just because it exceeds 1800 characters');
    const work = panel.locator('.attached-record-group').filter({hasText:'Saved output 199'});
    const workSummary = work.locator(':scope > summary');
    assert.equal(await work.evaluate(node => node.open),false);
    await workSummary.getByText('含中断或报错',{exact:true}).waitFor();
    let releasePage, pageStarted;
    const heldPage = new Promise(resolve => {releasePage = resolve;});
    const pagingStarted = new Promise(resolve => {pageStarted = resolve;});
    const olderReads = [];
    const holdHistory = async route => {
      const query = new URL(route.request().url()).searchParams;
      if (!query.has('before') || olderReads.length === 2) return route.continue();
      olderReads.push([query.get('before'), query.get('source_ref'), query.get('binding_ref')]);
      if (olderReads.length === 1) return route.continue();
      const response = await route.fetch(); pageStarted(); await heldPage;
      await route.fulfill({response});
    };
    await page.request.post(new URL('/fixture/history-body-drop',url).href);
    await page.route('**/api/chat/codex-attached?*',holdHistory);
    const transcript = panel.locator('.attached-conversation-messages');
    const partial = page.waitForResponse(response =>
      new URL(response.url()).searchParams.has('before') && response.status() === 200);
    await transcript.focus(); await page.keyboard.press('Home');
    await partial;
    await panel.getByRole('alert').waitFor();
    assert.equal(await longDialogue.count(),1,'An interrupted page keeps the saved conversation visible');
    await page.screenshot({path:resolve(outputDir,'attached-history-interrupted-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:resolve(outputDir,'attached-history-interrupted-narrow.png'),animations:'disabled'});
    await page.setViewportSize({width:1512,height:982});
    await Promise.race([pagingStarted, page.waitForTimeout(4_000).then(() => {throw new Error('An interrupted response with successful headers did not automatically resume history');})]);
    assert.ok(olderReads[0].every(Boolean),'The request identifies the original history and position');
    assert.deepEqual(olderReads[1],olderReads[0],'Automatic recovery retries the same source and position');
    await longDialogue.locator('p').first().click();
    const summaryTop = (await workSummary.boundingBox()).y;
    releasePage();
    await work.getByText('Saved output 110',{exact:true}).waitFor({state:'attached'});
    await panel.getByRole('alert').waitFor({state:'hidden'});
    assert.ok(Math.abs((await workSummary.boundingBox()).y - summaryTop) < 2,'Prepending a page keeps the source summary at the same reading position');
    await page.screenshot({path:resolve(outputDir,'attached-history-recovered-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:resolve(outputDir,'attached-history-recovered-narrow.png'),animations:'disabled'});
    await page.setViewportSize({width:1512,height:982});
    await page.unroute('**/api/chat/codex-attached?*',holdHistory);
    await workSummary.focus(); await page.keyboard.press('Enter');
    const expandedGroup = await work.elementHandle();
    await scrollHistory(page,panel,-1);
    await panel.getByText('请核对这些结果，并说明未通过的检查。',{exact:true}).waitFor();
    assert.equal(await expandedGroup.evaluate(node => node.isConnected && node.open),true,'Older pages retain the expanded source group even when its last record is trimmed');
    await panel.getByText('Saved output 0',{exact:true}).waitFor({state:'attached'});
    assert.ok(await panel.locator('article').count() <= 300);
    // Returning through newer tool pages must preserve the same disclosure and
    // keep every original row reachable, rather than remounting a closed group.
    const settledTranscript = panel.locator('.attached-conversation-messages[aria-busy="false"]');
    for (let pageNumber = 0; pageNumber < 5 && !await longDialogue.count(); pageNumber++) {
      // A prior read may still be applying its retained window. Scroll after
      // the transcript is ready to consume another page gesture.
      await settledTranscript.waitFor();
      const read = page.waitForResponse(response => {
        const source = new URL(response.url());
        return source.pathname === '/api/chat/codex-attached' && source.searchParams.has('after');
      });
      await scrollHistory(page,panel,1);
      const response = await read;
      assert.ok(response.ok(), 'The original source returns the requested newer page');
      const tail = (await response.json()).messages.at(-1);
      if (tail) await transcript.locator(`article[data-record-id="${tail.id}"]`).waitFor({state:'attached'});
      await settledTranscript.waitFor();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await expandedGroup.evaluate(node => node.isConnected && node.open),true,'Newer pages preserve the expanded group');
    }
    await longDialogue.waitFor();
    await (await expandedGroup.$(':scope > summary')).click();
    await scrollHistory(page,panel,1);
    await page.setViewportSize({width:390,height:844});
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),true);
    await page.screenshot({path:resolve(outputDir,'attached-codex-dialogue-primary-phone.png'),animations:'disabled'});
    await page.setViewportSize({width:1512,height:982});
    await page.screenshot({path:resolve(outputDir,'attached-composer-long-mixed-desktop.png'),animations:'disabled'});
    const inputsBeforeLanguage = await inputCount();
    await page.evaluate(() => localStorage.setItem('loopx-pw-locale','en'));
    await page.reload();
    const englishHelp = page.getByRole('button',{name:'Reply keyboard shortcuts',exact:true});
    await englishHelp.focus();
    await page.getByRole('tooltip').filter({hasText:'Command+Enter also sends while idle'}).waitFor();
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:resolve(outputDir,'attached-composer-help-english-narrow.png'),animations:'disabled'});
    assert.equal(await inputCount(),inputsBeforeLanguage,'Changing language and reading help cannot submit native input');
    await page.evaluate(() => localStorage.setItem('loopx-pw-locale','zh-CN'));
    await page.reload();
    const recoveryDraft = panel.getByRole('textbox',{name:'回复 worker',exact:true});
    await recoveryDraft.waitFor();
    await recoveryDraft.fill('Keep this draft with the original Session.');
    await longDialogue.waitFor();
    await page.setViewportSize({width:1200,height:900});
    const transcriptRecords = panel.locator('.attached-conversation-messages article');
    const attachedPath = '/api/chat/codex-attached';
    const workerRead = url => {
      const {pathname,searchParams} = new URL(url);
      return pathname === attachedPath && searchParams.get('agent_id') === 'worker' && !searchParams.has('operation_id') ? searchParams : null;
    };
    const heldPoll = Promise.withResolvers();
    const heldOlder = Promise.withResolvers();
    const olderChecked = Promise.withResolvers();
    // Start a tail poll, then authorize an older page before rebinding. Deliver
    // the poll's denial first, while the successful older page is still in flight.
    const race = async route => {
      const query = workerRead(route.request().url());
      if (query?.has('revision')) await heldPoll.promise;
      if (!query?.has('before')) return route.continue();
      const response = await route.fetch({timeout:4000});
      olderChecked.resolve(response);
      await heldOlder.promise;
      await route.fulfill({response});
    };
    const attachedRequests = '**/api/chat/codex-attached?*';
    await page.route(attachedRequests,race);
    try {
      await page.waitForRequest(request => workerRead(request.url())?.has('revision'),{timeout:4000});
      const olderRequest = page.waitForRequest(request => workerRead(request.url())?.has('before'),{timeout:4000});
      await scrollHistory(page,panel,-1);
      await olderRequest;
      const older = await olderChecked.promise;
      assert.equal(older.status(),200);
      assert.ok((await older.json()).messages.length > 0,'The native owner authorized a nonempty page before rebinding');
      const rejectedRead = page.waitForResponse(response => response.status() === 409 && workerRead(response.url())?.has('revision'),{timeout:4000});
      assert.ok((await page.request.post(new URL('/fixture/rebind',url).href)).ok());
      heldPoll.resolve();
      await rejectedRead;
      await panel.getByRole('button',{name:'重新连接',exact:true}).waitFor({timeout:2000});
      assert.equal(await transcriptRecords.count(),0,'The denial withdraws existing history while paging');
      const latePage = page.waitForResponse(response => response.status() === 200 && workerRead(response.url())?.has('before'),{timeout:4000});
      heldOlder.resolve();
      await (await latePage).finished();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await transcriptRecords.count(),0,'A page authorized before rebinding cannot restore rejected history');
    } finally {
      heldPoll.resolve();
      heldOlder.resolve();
      await page.unroute(attachedRequests,race);
    }
    await page.screenshot({path:resolve(outputDir,'attached-binding-rejected-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:resolve(outputDir,'attached-binding-rejected-narrow.png'),animations:'disabled'});
    assert.equal(await transcriptRecords.count(),0,'An explicitly rejected binding must withdraw the old transcript');
    assert.equal(await recoveryDraft.inputValue(),'Keep this draft with the original Session.');
    assert.equal(await panel.getByRole('button',{name:'发送到原会话',exact:true}).isDisabled(),true);
    await openOriginal.click();
    await panel.getByRole('alert').filter({hasText:'binding is invalid or changed'}).waitFor();
    assert.equal((await (await page.request.get(new URL('/fixture/opened',url).href)).json()).count,1);
    const automaticRead = await page.waitForRequest(request => {
      const source = new URL(request.url());
      return request.method() === 'GET' && source.pathname === '/api/chat/codex-attached'
        && source.searchParams.get('agent_id') === 'worker';
    }, {timeout: 2100}).catch(error => {
      if (error.name !== 'TimeoutError') throw error;
      return null;
    });
    assert.equal(automaticRead,null,'A rejected binding does not poll the original owner again');
    // Rechecking before the owner restores the binding must not remove the
    // only recovery action when the child reader is unmounted. Keep the exact
    // selection, withhold its old records and wait for another explicit retry.
    const originalUrl = page.url();
    await panel.getByRole('button',{name:'重新连接',exact:true}).click();
    await recoveryDraft.waitFor({state:'hidden'});
    await panel.getByText('正在连接原会话…',{exact:true}).waitFor({state:'hidden'});
    await page.setViewportSize({width:1200,height:900});
    await page.screenshot({path:resolve(outputDir,'attached-binding-first-retry-desktop.png'),animations:'disabled'});
    await page.setViewportSize({width:390,height:844});
    await page.screenshot({path:resolve(outputDir,'attached-binding-first-retry-narrow.png'),animations:'disabled'});
    const retry = panel.getByRole('button',{name:'重新连接',exact:true});
    assert.equal(await retry.count(),1,'An unsuccessful recheck keeps one retry for the selected original Session');
    assert.equal(page.url(),originalUrl,'An unavailable selection never substitutes another Session');
    assert.equal(await transcriptRecords.count(),0);
    assert.equal(await panel.getByRole('button',{name:'发送到原会话',exact:true}).count(),0);
    const backgroundRead = await page.waitForRequest(request => request.method() === 'GET'
      && new URL(request.url()).pathname === attachedPath, {timeout:2100}).catch(error => {
      if (error.name !== 'TimeoutError') throw error;
      return null;
    });
    assert.equal(backgroundRead,null,'An absent selected binding waits for an explicit retry');
    await page.request.post(new URL('/fixture/restore-binding',url).href);
    await retry.focus();
    await page.keyboard.press('Enter');
    await longDialogue.waitFor();
    assert.equal(page.url(),originalUrl,'Recovery reopens the same original Session without reloading');
    assert.equal(await recoveryDraft.inputValue(),'Keep this draft with the original Session.');
    assert.equal(await inputCount(),inputsBeforeLanguage,'Rechecking the original binding does not submit the retained draft');
  } finally {
    clearTimeout(timer); lines.close();
    if (context) await context.close();
    if (child.exitCode === null) {child.kill(); await once(child,'exit');}
  }
}
