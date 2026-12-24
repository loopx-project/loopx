import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { Workdirs, isWithinWorkdirs } from '../src/workdirs.js';
import { currentWorkbenchRoots, registeredGoalRoot, workbenchCandidates, workspaceRef } from '../src/adapters/loopx/core.js';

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
  const outside = dirs.rootsRevision;
  assert.ok(outside);
  const first = dirs.withCurrentRoots(async () => {
    assert.equal(dirs.rootsRevision, undefined, 'a private grant must not seed shared idle state');
    assert.ok(isWithinWorkdirs(project, dirs.all()));
    detached = finish.promise.then(() => dirs.roots());
    started.resolve();
    await release.promise;
    assert.deepEqual(dirs.roots(), [fixed, project]);
  });
  await started.promise;
  assert.equal(dirs.rootsRevision, outside);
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

test('workspace discovery and registeredGoalRoot isolate unrelated per-goal registry errors and fail closed on global ones', async (t) => {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'workbench-registry-isolation-')));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const healthyRepo = join(root, 'healthy');
  const brokenRepo = join(root, 'broken');
  mkdirSync(healthyRepo);
  mkdirSync(brokenRepo);
  const cliFor = (payload: Record<string, unknown>, exitCode = 1) => ({
    command: [process.execPath, '-e', `console.log(process.argv[1]); process.exit(${exitCode});`, JSON.stringify(payload), '--'],
    registry: join(root, 'registry.json'),
    cwd: root,
  });

  const scopedCli = cliFor({
    ok: false,
    goals: [
      { id: 'goal-healthy', repo: healthyRepo, status: 'active' },
      { id: 'goal-broken', repo: brokenRepo, status: 'active' },
    ],
    problems: ['goal-broken: missing adapter.kind'],
    problem_diagnostics: [{
      schema_version: 'loopx_contract_error_diagnostic_v0',
      severity: 'error',
      scope: 'goal',
      code: 'registry_goal_missing_adapter_kind',
      message: 'goal-broken: missing adapter.kind',
      goal_id: 'goal-broken',
    }],
  }, 1);
  assert.equal(await registeredGoalRoot('goal-healthy', scopedCli), healthyRepo);
  assert.equal(await registeredGoalRoot('goal-broken', scopedCli), null);
  assert.deepEqual((await workbenchCandidates(scopedCli, healthyRepo, [])).registered, [healthyRepo]);

  const duplicateCli = cliFor({
    ok: true,
    goals: [
      { id: 'goal-dup', repo: healthyRepo, status: 'active' },
      { id: 'goal-dup', repo: brokenRepo, status: 'active' },
    ],
  }, 0);
  assert.equal(await registeredGoalRoot('goal-dup', duplicateCli), null);

  const globalCli = cliFor({
    ok: false,
    goals: [{ id: 'goal-healthy', repo: healthyRepo, status: 'active' }],
    problems: ['non-object goal entry'],
    problem_diagnostics: [{
      schema_version: 'loopx_contract_error_diagnostic_v0',
      severity: 'error',
      scope: 'global',
      code: 'registry_goal_not_object',
      message: 'non-object goal entry',
    }],
  }, 1);
  assert.equal(await registeredGoalRoot('goal-healthy', globalCli), null);
  assert.deepEqual((await workbenchCandidates(globalCli, healthyRepo, [])).registered, []);
});
