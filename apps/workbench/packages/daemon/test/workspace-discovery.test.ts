import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { Workdirs, isWithinWorkdirs } from '../src/workdirs.js';
import { currentWorkbenchRoots, workbenchCandidates, workspaceRef } from '../src/adapters/loopx/core.js';

test('workspace discovery intersects Core write grants with local candidates', async (t) => {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'workbench-discovery-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const checkout = join(root, 'checkout');
  const writable = join(root, 'writable');
  const alias = join(root, 'alias');
  const unknown = join(root, 'unknown');
  const parent = join(root, 'parent');
  const readonlyChild = join(parent, 'restricted');
  mkdirSync(join(checkout, '.git'), { recursive: true });
  mkdirSync(readonlyChild, { recursive: true });
  mkdirSync(writable);
  mkdirSync(unknown);
  symlinkSync(writable, alias);
  const nested = join(writable, 'registered');
  const inactive = join(writable, 'inactive');
  const launch = join(writable, 'launch');
  const readOnlyNested = join(readonlyChild, 'registered');
  for (const path of [nested, inactive, launch, readOnlyNested]) mkdirSync(path);
  const projects = [
    { goal_workspace_ref: workspaceRef(writable), grant: 'workspace_write' },
    { goal_workspace_ref: workspaceRef(checkout), grant: 'workspace_read' },
    { goal_workspace_ref: workspaceRef(realpathSync(homedir())), grant: 'workspace_write' },
    { title: unknown, grant: 'workspace_write' },
    { goal_workspace_ref: workspaceRef(parent), grant: 'workspace_write' },
    { goal_workspace_ref: workspaceRef(readonlyChild), grant: 'workspace_read' },
  ];
  const server = createServer((req, res) => {
    assert.equal(req.url, '/api/chat/projects');
    res.end(JSON.stringify({ projects }));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const core = new URL('http://127.0.0.1:' + (server.address() as AddressInfo).port);
  const goals = [
    { repo: nested, status: 'active' }, { repo: inactive, status: 'inactive' },
    { repo: readOnlyNested, status: 'active' }, { repo: unknown, status: 'active' },
  ];
  const cli = {
    command: [process.execPath, '-e', 'console.log(process.argv[1])', JSON.stringify({ ok: true, goals }), '--'],
    registry: join(root, 'registry.json'), cwd: root,
  };
  const load = currentWorkbenchRoots(await workbenchCandidates(cli, checkout, [launch]), core);
  assert.deepEqual(await load(), [nested]);
  assert.deepEqual(await currentWorkbenchRoots(await workbenchCandidates(cli, checkout, [unknown, homedir(), alias, writable, parent, readonlyChild]), core)(), [nested, writable]);
  projects[0].grant = 'workspace_read';
  assert.deepEqual(await load(), []);
  projects.splice(0, projects.length);
  assert.deepEqual(await load(), []);
});

test('overlapping admissions keep their own roots and release them when the operation returns', async () => {
  const fixed = join(tmpdir(), 'fixed-project');
  const project = join(tmpdir(), 'discovered-project');
  let grants = [project];
  const dirs = new Workdirs([fixed], null, null, async () => [...grants]);
  const started = Promise.withResolvers<void>();
  const release = Promise.withResolvers<void>();
  const finish = Promise.withResolvers<void>();
  let detached: Promise<string[]> | undefined;
  const first = dirs.withCurrentRoots(async () => {
    assert.ok(isWithinWorkdirs(project, dirs.all()));
    detached = finish.promise.then(() => dirs.roots());
    started.resolve();
    await release.promise;
    assert.deepEqual(dirs.roots(), [fixed, project]);
  });
  await started.promise;
  grants = [];
  await dirs.withCurrentRoots(async () => {
    assert.deepEqual(dirs.roots(), [fixed]);
    assert.equal(isWithinWorkdirs(project, dirs.all()), false);
  });
  release.resolve();
  await first;
  finish.resolve();
  assert.deepEqual(await detached, [fixed]);
});

test('managed standalone Workbench installation checkouts never become a fallback user workspace', async (t) => {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'workbench-managed-checkout-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const devCheckout = join(root, 'dev-checkout');
  const managedCheckout = join(root, 'managed-loopx-workbench');
  const legacyManagedCheckout = join(root, 'managed-loochat');
  for (const dir of [devCheckout, managedCheckout, legacyManagedCheckout]) {
    mkdirSync(join(dir, '.git'), { recursive: true });
  }
  writeFileSync(join(managedCheckout, '.git', 'loopx-workbench-installed-revision'), 'a'.repeat(40) + '\n');
  writeFileSync(join(legacyManagedCheckout, '.git', 'loochat-installed-revision'), 'b'.repeat(40) + '\n');

  const server = createServer((_req, res) => res.end(JSON.stringify({ projects: [] })));
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const core = new URL('http://127.0.0.1:' + (server.address() as AddressInfo).port);
  const cli = {
    command: [process.execPath, '-e', 'console.log(JSON.stringify({ ok: true, goals: [] }))'],
    registry: join(root, 'registry.json'),
    cwd: root,
  };

  assert.deepEqual(
    await currentWorkbenchRoots(await workbenchCandidates(cli, devCheckout, []), core)(),
    [devCheckout],
  );
  assert.deepEqual(
    await currentWorkbenchRoots(await workbenchCandidates(cli, managedCheckout, []), core)(),
    [],
  );
  assert.deepEqual(
    await currentWorkbenchRoots(await workbenchCandidates(cli, legacyManagedCheckout, []), core)(),
    [],
  );
});
