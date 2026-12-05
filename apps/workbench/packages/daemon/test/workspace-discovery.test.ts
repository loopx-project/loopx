import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { homedir, tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { discoverWorkbenchRoots, workspaceRef } from '../src/adapters/loopx/core.js';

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
  assert.deepEqual(await discoverWorkbenchRoots(cli, core, checkout, [launch]), [nested]);
  assert.deepEqual(await discoverWorkbenchRoots(cli, core, checkout, [unknown, homedir(), alias, writable, parent, readonlyChild]), [nested, writable]);
});
