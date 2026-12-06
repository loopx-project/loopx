import { test } from 'node:test';
import { execFileSync } from 'node:child_process';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { AddressInfo } from 'node:net';
import { AgentRegistry } from '../src/agents.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const fixture = join(dirname(fileURLToPath(import.meta.url)), 'fixtures', 'fake-acp.mjs');

test('handover GET assembles exact Claude instance and session coordinates without spending a turn', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-handover-api-'));
  const cwd = join(root, 'project');
  mkdirSync(cwd);
  const accounts = [join(root, 'account-one'), join(root, 'account-two')];
  const registry = new AgentRegistry(accounts.map((dir, i) => ({
    id: `claude-${i + 1}`, adapter: 'claude', label: 'Claude Code',
    command: [process.execPath, fixture],
    env: { CLAUDE_CONFIG_DIR: dir, FAKE_SESSION_ROOT: dir, FAKE_ACP_SESSION: 'shared-session-id', ANTHROPIC_API_KEY: 'never-copy-this' },
  })), null);
  const store = new Store(join(root, 'data'));
  const manager = new ThreadManager(store, registry.adapters, new Workdirs([cwd], null), new AttachmentStore(join(root, 'data')));
  const server = createHttpServer({manager, token:'handover-test-token', webDir:null, version:'test'});
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const api = (path: string, body?: unknown) => fetch(base + path, { method:body ? 'POST':'GET', headers: {Authorization:'Bearer handover-test-token','Content-Type':'application/json'}, ...(body ? {body:JSON.stringify(body)} : {}) });
  try {
    for (let i = 0; i < accounts.length; i++) {
      const created = await api('/api/threads', {agent:`claude-${i+1}`,cwd,title:'同名 Claude 的交接'});
      const thread = await created.json() as {id:string};
      const empty = await (await api(`/api/threads/${thread.id}/handover`)).json() as {summary:string};
      // The clean brief of the auto handover: no coordinates to leak, just where to look.
      assert.match(empty.summary,/# 接手/);
      assert.ok(empty.summary.includes(cwd), 'the working directory is in it');
      assert.ok(empty.summary.includes(`loopx-context history ${thread.id}`));
      assert.equal((await api(`/api/threads/${thread.id}/turns`, {text:'继续完成测试'})).status,202);
      let ready = false;
      for (let n=0;n<100;n++) {
        if (manager.getThread(thread.id).status === 'idle') { ready = true; break; }
        await new Promise((r)=>setTimeout(r,25));
      }
      assert.ok(ready);
      const eventsBefore = manager.listEventsSince(thread.id,0);
      const session = join(accounts[i], 'projects', cwd.replace(/[^a-zA-Z0-9]/g,'-'), 'shared-session-id.jsonl');
      const fileBefore = readFileSync(session,'utf8');
      const result = await (await api(`/api/threads/${thread.id}/handover`)).json() as {summary:string};
      for (const value of ['# 接手', `loopx-context history ${thread.id}`, '继续完成测试', '## 进度（hub 从记录整理，可能不全）']) assert.ok(result.summary.includes(value), value);
      assert.doesNotMatch(result.summary,/never-copy-this|ANTHROPIC_API_KEY|FAKE_SESSION_ROOT|account-/, 'neither account\u2019s coordinates or secrets appear');
      assert.deepEqual(manager.listEventsSince(thread.id,0),eventsBefore);
      assert.equal(readFileSync(session,'utf8'),fileBefore);
      if (i === 1) {
        await api(`/api/threads/${thread.id}/turns`, {text:'slow'});
        const running = await api(`/api/threads/${thread.id}/handover`);
        assert.equal(running.status,200,'works while the source is running');
        assert.ok((await running.json() as {summary:string}).summary.includes(`loopx-context history ${thread.id}`));
      }
    }
    // An existing worktree may predate the hub and have no hub worktree metadata.
    const git = (args: string[]) => execFileSync('git', args, { cwd, stdio:'pipe' });
    git(['init','-q']);
    git(['-c','user.name=Test','-c','user.email=test@example.com','-c','commit.gpgsign=false','commit','--allow-empty','-qm','initial']);
    const tree = join(cwd,'.worktrees','existing');
    git(['worktree','add','-b','existing',tree]);
    const subdir = join(tree,'src');
    mkdirSync(subdir);
    const created = await api('/api/threads',{agent:'claude-1',cwd:subdir});
    assert.equal(created.status,201);
    const thread = await created.json() as {id:string};
    const summary = await (await api(`/api/threads/${thread.id}/handover`)).json() as {summary:string};
    // The brief carries the working place as one line, worktree and branch included.
    assert.ok(summary.summary.includes(`工作目录 ${subdir}（worktree ${tree}，分支 existing）`), summary.summary);
    assert.match(summary.summary, /沿用它和未提交的改动/);
    assert.equal(git(['branch','--show-current']).toString().trim() === 'existing',false,'the main checkout was not switched');
    assert.equal((await fetch(base+'/api/threads/nope/handover')).status,401);
    assert.equal((await api('/api/threads/nope/handover')).status,404);
  } finally {
    server.closeAllConnections();
    await new Promise<void>((r)=>server.close(()=>r()));
    await manager.shutdown();
    store.close();
    rmSync(root,{recursive:true,force:true});
  }
});

test('a turn that fails because the plan ran out is marked so another agent can take over', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-plan-exhausted-'));
  const cwd = join(root, 'project');
  mkdirSync(cwd);
  const registry = new AgentRegistry([{ id: 'claude', adapter: 'claude', label: 'Claude Code', command: [process.execPath, fixture], env: { CLAUDE_CONFIG_DIR: join(root, 'claude'), FAKE_SESSION_ROOT: join(root, 'claude') } }], null);
  const store = new Store(join(root, 'data'));
  const manager = new ThreadManager(store, registry.adapters, new Workdirs([cwd], null), new AttachmentStore(join(root, 'data')));
  try {
    const thread = await manager.createThread({ agent: 'claude', cwd });
    const ended = async () => {
      for (let n = 0; n < 200 && manager.getThread(thread.id).status === 'running'; n++) await new Promise((r) => setTimeout(r, 25));
      return manager.listEventsSince(thread.id, 0).filter((e) => e.type === 'turn.error').at(-1);
    };
    await manager.startTurn(thread.id, { text: 'out of plan' });
    const error = await ended();
    assert.equal(error?.data.code, 'plan_exhausted');
    assert.match(String(error?.data.message), /session limit/);
    // Any other failure keeps no code: the button is only for a plan that ran out.
    assert.equal(registry.adapters.get('claude')!.planExhausted!('Internal error'), false);
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(root, { recursive: true, force: true });
  }
});

test('history summary endpoint stays authenticated and readable for historical handover turns', async () => {
  const root = mkdtempSync(join(tmpdir(), 'loochat-handover-history-'));
  const store = new Store(root);
  const registry = new AgentRegistry([{ id: 'pi', adapter: 'pi', command: [process.execPath, fixture] }], null);
  const manager = new ThreadManager(store, registry.adapters, new Workdirs([root], null), new AttachmentStore(root));
  const server = createHttpServer({ manager, token: 'history-token', webDir: null, version: 'test' });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const get = (path: string) => fetch(base + path, { headers: { Authorization: 'Bearer history-token' } });
  try {
    store.createThread({ id: 'source', agent: 'pi', cwd: root, title: 'source', agentSessionId: null, permissionMode: 'default', model: null, effort: null });
    store.appendEvent('source', 'summary-turn', 'turn.started', { text: 'summary prompt', handover: 'pi2' });
    store.appendEvent('source', 'summary-turn', 'message.delta', { text: 'summary answer' });
    store.appendEvent('source', 'summary-turn', 'turn.done', {});
    const summaryPath = '/api/threads/source/history/summary?turn=summary-turn';
    assert.equal((await fetch(base + summaryPath)).status, 401);
    assert.equal((await get('/api/threads/source/history/summary')).status, 400);
    assert.equal((await get('/api/threads/source/history/summary?turn=missing')).status, 404);
    const summary = await (await get(summaryPath)).json() as any;
    assert.equal(summary.prompt, 'summary prompt'); assert.equal(summary.text, 'summary answer');
    assert.equal((await get(summaryPath + '&cursor=-1')).status, 400);
    // Retired legacy endpoints return 404.
    assert.equal((await get('/api/threads/source/history/handover')).status, 404);
    assert.equal((await fetch(`${base}/api/threads/source/handover-thread`, { method: 'POST', headers: { Authorization: 'Bearer history-token', 'Content-Type': 'application/json' }, body: '{}' })).status, 404);
    assert.equal((await fetch(`${base}/api/threads/source/handover-link`, { method: 'DELETE', headers: { Authorization: 'Bearer history-token' } })).status, 404);
  } finally {
    server.closeAllConnections(); await new Promise<void>((resolve) => server.close(() => resolve()));
    await manager.shutdown(); store.close(); rmSync(root, { recursive: true, force: true });
  }
});
