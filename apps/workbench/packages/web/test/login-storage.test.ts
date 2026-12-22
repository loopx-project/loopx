import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, loadToken, saveToken } from '../src/api';
import { ResumeLocalLogin } from '../src/components/LinkLoginNotice';
import { captureLinkToken, savedLocalLogin, takeInitialLogin } from '../src/link-auth';
import { containsLogin } from '../src/login-storage';
import { cachedQuota, rememberQuota } from '../src/quota-cache';
import { cachedRouterThreadId, rememberRouterThreadId } from '../src/history-cache';
import { peekCachedPage, refreshHistoryPage, watchHistory, type HistoryPage } from '../src/history';

const loginQuery = (token: string) => new URLSearchParams({ token }).toString();

function browser(ctx: TestContext, host = 'localhost') {
  const storage = () => {
    const map = new Map<string, string>();
    return {
      getItem: (k: string) => map.get(k) ?? null,
      setItem: (k: string, v: string) => map.set(k, v),
      removeItem: (k: string) => map.delete(k),
      values: () => [...map.values()],
    };
  };
  const normal = storage(), tab = storage();
  const location = new URL('http://' + host + '/#/goals');
  const history = { replaceState(_state: unknown, _title: string, route: string) {
    location.href = new URL(route, location).href;
  } };
  const world = { localStorage: normal, sessionStorage: tab, window: {}, location, history };
  for (const [key, value] of Object.entries(world)) {
    const old = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => {
      if (old) Object.defineProperty(globalThis, key, old);
      else Reflect.deleteProperty(globalThis, key);
    });
  }
  const start = () => {
    runInNewContext(readFileSync(new URL('../public/bootstrap.js', import.meta.url), 'utf8'),
      { ...world, URL, URLSearchParams });
    assert.equal(location.href.includes('token='), false);
    const active = takeInitialLogin();
    assert.equal(Object.hasOwn(world.window, 'takeWorkbenchLogin'), false);
    return active;
  };
  return { normal, tab, location, start };
}

test('temporary sign-in uses its own scope on first paint, hash change and reload', ctx => {
  const { normal, tab, location, start } = browser(ctx);
  saveToken('profile-example');
  location.hash = '/goals?' + loginQuery('wl_first');
  assert.equal(start(), 'wl_first');
  assert.equal(location.hash, '#/goals');
  assert.equal(start(), 'wl_first');
  assert.equal(savedLocalLogin('wl_first'), 'profile-example');
  assert.equal(containsLogin('wl_first'), true);
  assert.equal(containsLogin('profile-example'), true);
  location.hash = loginQuery('wl_second');
  assert.equal(captureLinkToken(), 'wl_second');
  assert.equal(location.hash, '');
  assert.equal(savedLocalLogin('wl_first'), '');
  assert.deepEqual(tab.values(), ['wl_second']);
  assert.equal(normal.getItem('calli.token'), 'profile-example');
  assert.equal(loadToken(), 'wl_second');
  saveToken(savedLocalLogin('wl_second'));
  assert.equal(start(), 'profile-example');
  assert.deepEqual(tab.values(), []);
});

test('rejecting a tab link stays signed out and explicit sign-out also forgets the saved login', ctx => {
  const { normal, location, start } = browser(ctx);
  saveToken('profile-example');
  location.search = '?' + loginQuery('wl_expired');
  assert.equal(start(), 'wl_expired');
  saveToken('', true);
  assert.equal(start(), '');
  assert.equal(normal.getItem('calli.token'), 'profile-example');
  location.hash = loginQuery('wl_next');
  assert.equal(start(), 'wl_next');
  saveToken('');
  assert.equal(start(), '');
  assert.equal(normal.getItem('calli.token'), null);
});

test('links without a saved local login keep their existing lifetime and cannot switch back', ctx => {
  const { normal, location, start } = browser(ctx);
  location.hash = loginQuery('wl_first');
  assert.equal(start(), 'wl_first');
  assert.equal(normal.getItem('calli.token'), 'wl_first');
  location.hash = loginQuery('wl_second');
  assert.equal(start(), 'wl_second');
  assert.equal(savedLocalLogin('wl_second'), '');
  assert.equal(normal.getItem('calli.token'), 'wl_second');
});

test('never offer a saved device login on a remote host', ctx => {
  const { location, start } = browser(ctx, 'workbench.invalid');
  saveToken('profile-example');
  location.hash = loginQuery('wl_remote');
  assert.equal(start(), 'wl_remote');
  assert.equal(savedLocalLogin('wl_remote'), '');
});

test('a temporary tab cannot reuse or overwrite the device cache when another tab writes', ctx => {
  const { normal, tab, location, start } = browser(ctx);
  saveToken('profile-example');
  location.hash = loginQuery('wl_temporary');
  assert.equal(start(), 'wl_temporary');
  const url = '/api/agents/one/quota';
  const owner = { windows: [], checkedAt: '2026-10-15T10:00:00Z' };
  const other = { windows: [], checkedAt: '2026-10-15T12:00:00Z' };
  const written = JSON.stringify({ [url]: owner });
  normal.setItem('calli.quota.v1', written);
  assert.equal(cachedQuota(url), null);
  rememberQuota(url, other);
  rememberRouterThreadId('local', 'example-thread');
  assert.equal(normal.getItem('calli.quota.v1'), written);
  assert.equal(normal.getItem('calli.router.v1'), null);
  assert.ok(tab.getItem('calli.router.v1')?.includes('example-thread'));
  assert.deepEqual(cachedQuota(url), other);
  saveToken(savedLocalLogin('wl_temporary'));
  assert.deepEqual(cachedQuota(url), owner);
  assert.deepEqual(tab.values(), []);
});

for (const entry of ['watch', 'refresh']) {
  for (const destination of ['local', 'link']) {
    test(`late ${entry} cannot populate history after switching to ${destination}`, async ctx => {
      const { normal, tab, location } = browser(ctx);
      saveToken('profile-example');
      const openLink = () => {
        location.hash = loginQuery('wl_temporary');
        assert.equal(captureLinkToken(), 'wl_temporary');
      };
      if (destination === 'local') openLink();
      const source = new Api(loadToken());
      const id = 'example-thread';
      let finish!: (page: HistoryPage) => void;
      source.historyPage = async () => new Promise<HistoryPage>(resolve => { finish = resolve; });
      const abort = new AbortController();
      const pending = entry === 'watch' ? watchHistory(source, id, abort.signal, {
        page() { assert.fail('aborted subscription dispatched'); }, events() {}, error() {},
      }) : refreshHistoryPage(source, id);
      abort.abort();
      if (destination === 'local') saveToken(savedLocalLogin('wl_temporary'));
      else openLink();
      const current = new Api(loadToken());
      assert.equal(current.ownsLoginCache, true);
      assert.equal(source.ownsLoginCache, false);
      finish({
        events: [{ threadId: id, turnId: 'one', type: 'turn.started', seq: 1,
          ts: '2026-01-01T12:00:00Z', data: { text: 'late-record' } }],
        snapshotSeq: 1, nextCursor: null, hasOlder: false,
      });
      await pending;
      assert.equal(peekCachedPage(current, id), null);
      for (const store of [normal, tab]) assert.doesNotMatch(store.getItem('calli.history.v1') ?? '', /late-record/);
    });
  }
}

test('opening and closing a tab link preserves existing device caches', ctx => {
  const { location, start } = browser(ctx);
  saveToken('profile-example');
  const quota = { windows: [], checkedAt: '2026-10-15T10:00:00Z' };
  rememberQuota('/example', quota);
  rememberRouterThreadId('local', 'profile-thread');
  location.hash = loginQuery('wl_temporary');
  assert.equal(start(), 'wl_temporary');
  assert.equal(cachedRouterThreadId('local'), null);
  assert.equal(cachedQuota('/example'), null);
  saveToken(savedLocalLogin('wl_temporary'));
  assert.equal(cachedRouterThreadId('local'), 'profile-thread');
  assert.deepEqual(cachedQuota('/example'), quota);
});

test('when a link cannot be saved, its reads never use the device cache', ctx => {
  const { normal, tab, location, start } = browser(ctx);
  saveToken('profile-example');
  tab.setItem = () => { throw new Error('storage full'); };
  location.hash = loginQuery('wl_temporary');
  assert.equal(start(), 'wl_temporary');
  assert.equal(loadToken(), 'wl_temporary');
  rememberRouterThreadId('local', 'temporary-thread');
  assert.equal(normal.getItem('calli.router.v1'), null);
  assert.equal(normal.getItem('calli.token'), 'profile-example');
  saveToken('');
});

test('a single click resumes only the revalidated local account while both logins still match', async ctx => {
  const { normal, location, start } = browser(ctx);
  const before = Object.getOwnPropertyDescriptor(globalThis, 'React');
  Object.assign(globalThis, { React });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    if (before) Object.defineProperty(globalThis, 'React', before);
    else Reflect.deleteProperty(globalThis, 'React');
  });
  saveToken('profile-example');
  location.hash = loginQuery('wl_temporary');
  const token = start();
  const switched: string[] = [];
  let failed = 0;
  let finish!: (response: Response) => void;
  const calls: [string, RequestInit][] = [];
  ctx.mock.method(globalThis, 'fetch', (url: string, init: RequestInit) => {
    calls.push([url, init]);
    return new Promise<Response>(resolve => { finish = resolve; });
  });
  await act(async () => {
    ui = create(React.createElement(ResumeLocalLogin, { token, className: 'primary',
      onReplaced: next => switched.push(next), onFailure: () => failed++ }));
  });
  const click = () => ui.root.findByType('button').props.onClick();
  assert.equal(calls.length, 0);
  await act(async () => { click(); click(); });
  assert.equal(calls.length, 1);
  const [[url, init]] = calls;
  assert.equal(url, '/api/auth/kind');
  assert.equal(init.mode, 'same-origin');
  assert.equal(init.redirect, 'error');
  assert.equal(init.cache, 'no-store');
  assert.equal(new Headers(init.headers).get('Authorization'), 'Bearer profile-example');
  await act(async () => finish(Response.json({ kind: 'link', linkId: 'example', expiresAt: '' })));
  assert.equal(failed, 1);
  assert.deepEqual(switched, []);
  await act(async () => click());
  normal.removeItem('calli.token');
  await act(async () => finish(Response.json({ kind: 'permanent' })));
  assert.equal(failed, 2);
  assert.deepEqual(switched, []);
  assert.equal(loadToken(), token);
  normal.setItem('calli.token', 'profile-restored');
  await act(async () => click());
  await act(async () => finish(Response.json({ kind: 'permanent' })));
  assert.deepEqual(switched, ['profile-restored']);
});
