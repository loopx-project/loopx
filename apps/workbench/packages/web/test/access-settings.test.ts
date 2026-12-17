import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { AccessSettings } from '../src/components/AccessSettings';
import { canImportLocalLogin, localLoginCandidate, type AuthKind } from '../src/link-auth';
import { t } from '../src/i18n';

const file = (text: string, name = '.env') => new File([text], name);
const link = { kind: 'link', linkId: 'temporary', scope: 'read', expiresAt: '' } as const;

test('local file login is limited to loopback HTTP origins', () => {
  for (const host of ['localhost', '127.0.0.1', '[::1]']) {
    assert.equal(canImportLocalLogin('http://' + host + ':8080'), true);
  }
  for (const origin of ['null', 'file:///tmp', 'https://localhost.example.org', 'https://workbench.invalid', 'http://localhost@other.invalid']) {
    assert.equal(canImportLocalLogin(origin), false);
  }
});

test('extracts only an unambiguous literal Workbench token without evaluating the file', async () => {
  for (const name of ['LOOPX_WORKBENCH', 'LOOCHAT', 'CALLI', 'RAH']) {
    assert.equal(await localLoginCandidate(file('# comment\r\nexport ' + name + '_TOKEN="valid-value" # trailing\r\n')), 'valid-value');
  }
  for (const text of ['', 'OTHER_TOKEN=unrelated', '#LOOPX_WORKBENCH_TOKEN=comment', 'LOOPX_WORKBENCH_TOKEN=',
    'LOOPX_WORKBENCH_TOKEN=$OTHER', 'LOOPX_WORKBENCH_TOKEN=$(echo unsafe)', 'LOOPX_WORKBENCH_TOKEN=wl_temporary',
    'LOOPX_WORKBENCH_TOKEN=a\nLOOCHAT_TOKEN=b', 'LOOPX_WORKBENCH_TOKEN=a\nLOOPX_WORKBENCH_TOKEN=b']) {
    assert.equal(await localLoginCandidate(file(text)), null);
  }
  assert.equal(await localLoginCandidate(file('LOOPX_WORKBENCH_TOKEN=value', 'notes.txt')), null);
  assert.equal(await localLoginCandidate(file('LOOPX_WORKBENCH_TOKEN=' + 'x'.repeat(65536))), null);
});

test('link login verifies only the selected value, preserves manual login and drops stale results', async ctx => {
  const before = ['React', 'location'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)] as const);
  Object.assign(globalThis, { React });
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL('http://localhost/') });
  let ui!: ReactTestRenderer;
  ctx.after(async () => {
    await act(async () => ui?.unmount());
    for (const [key, descriptor] of before) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else Reflect.deleteProperty(globalThis, key);
    }
  });
  const requests: { url: string; init: RequestInit }[] = [];
  const replaced: string[] = [];
  let complete!: (response: Response) => void;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    requests.push({ url, init });
    const auth = new Headers(init.headers).get('Authorization');
    if (auth === 'Bearer wrong') return new Response(null, { status: 401 });
    if (auth === 'Bearer temporary') return Response.json(link);
    if (auth === 'Bearer offline') throw new Error('do not display transport details');
    if (auth === 'Bearer slow') return new Promise<Response>(resolve => { complete = resolve; });
    return Response.json({ kind: 'permanent' });
  });
  const render = (auth: AuthKind | null, localView = true, token = 'current') =>
    React.createElement(AccessSettings, { auth, token, localView, onReplaced: (next: string) => replaced.push(next) });
  await act(async () => { ui = create(React.cloneElement(render(null), { loading: true })); });
  assert.deepEqual(ui.root.findByProps({ role: 'status' }).children, [t('access.verifying')]);
  assert.equal(ui.root.findAllByType('button').length, 0);
  await act(async () => ui.update(render(null)));
  assert.deepEqual(ui.root.findByProps({ role: 'status' }).children, [t('access.currentUnknown')]);
  assert.equal(ui.root.findAllByType('button').length, 0);
  await act(async () => ui.update(render(link, false)));
  assert.equal(ui.root.findAllByProps({ type: 'file' }).length, 0);
  assert.equal(ui.root.findAllByProps({ type: 'password' }).length, 1);
  await act(async () => ui.update(render(link)));
  const select = async (f?: File) => {
    const currentTarget = { files: f ? [f] : [], value: 'selected' };
    await act(async () => ui.root.findByProps({ type: 'file' }).props.onChange({ currentTarget }));
    assert.equal(currentTarget.value, '');
  };
  await select();
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  await select(file('OTHER_TOKEN=private-field'));
  assert.equal(ui.root.findByProps({ role: 'alert' }).children[0], t('access.invalidFile'));
  await select({ name: '.env', size: 1, text: () => Promise.reject(new Error('private-field')) } as File);
  assert.equal(requests.length, 0);
  const choose = (candidate: string) => select(file('OTHER_TOKEN=private-field\nLOOPX_WORKBENCH_TOKEN=' + candidate));
  for (const candidate of ['wrong', 'temporary', 'offline']) {
    await choose(candidate);
    assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.doesNotMatch(JSON.stringify(ui.toJSON()), /private-field|transport details/);
  }
  assert.equal(replaced.length, 0);
  await choose('validated-value');
  assert.deepEqual(replaced, ['validated-value']);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /validated-value|private-field/);
  assert.equal(requests.length, 4);
  for (const { url, init } of requests) {
    assert.equal(url, '/api/auth/kind');
    assert.equal(init.body, undefined);
    assert.equal(init.redirect, 'error');
    assert.equal(init.mode, 'same-origin');
    assert.equal(init.cache, 'no-store');
    assert.doesNotMatch(JSON.stringify(init), /private-field/);
  }
  assert.equal(new Headers(requests.at(-1)!.init.headers).get('Authorization'), 'Bearer validated-value');
  ctx.mock.timers.enable({ apis: ['setTimeout'] });
  await choose('slow');
  await act(async () => ctx.mock.timers.tick(15_000));
  assert.ok(requests.at(-1)!.init.signal?.aborted);
  assert.equal(ui.root.findByProps({ role: 'alert' }).children[0], t('access.unreachable'));
  await act(async () => complete(Response.json({ kind: 'permanent' })));
  assert.equal(replaced.length, 1);
  await choose('slow');
  assert.equal(ui.root.findByProps({ type: 'submit' }).props.disabled, true);
  await act(async () => ui.update(render({ ...link, scope: 'operator' }, true, 'other')));
  assert.ok(requests.at(-1)!.init.signal?.aborted);
  await act(async () => complete(Response.json({ kind: 'permanent' })));
  assert.equal(replaced.length, 1);
  await act(async () => ui.root.findByProps({ type: 'password' }).props.onChange({ target: { value: 'manual' } }));
  await act(async () => ui.root.findByType('form').props.onSubmit({ preventDefault() {} }));
  assert.deepEqual(replaced, ['validated-value', 'manual']);
});
