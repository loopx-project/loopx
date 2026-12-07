import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

test('the E2E daemon ignores an ambient Codex profile and keeps explicit fixture profiles', (t) => {
  const directory = mkdtempSync(join(tmpdir(), 'loopx-e2e-codex-profile-'));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  const ambient = join(directory, 'ambient');
  const explicit = join(directory, 'explicit');
  for (const [profile, server] of [[ambient, 'ambient-sentinel'], [explicit, 'explicit-fixture']]) {
    mkdirSync(profile);
    writeFileSync(join(profile, 'config.toml'), `[mcp_servers.${server}]\ncommand = "fixture"\n`);
  }
  const harness = new URL('../harness.mjs', import.meta.url).href;
  const program = `
    import assert from 'node:assert/strict';
    import { join } from 'node:path';
    import { api, repoRoot, startDaemon } from ${JSON.stringify(harness)};
    const command = [process.execPath, join(repoRoot, 'daemon/test/fixtures/fake-codex.mjs')];
    const daemon = await startDaemon({}, { agents: [
      { id: 'codex', adapter: 'codex', command },
      { id: 'codex-fixture', adapter: 'codex', command, env: { CODEX_HOME: ${JSON.stringify(explicit)} } },
    ] });
    try {
      const reply = await api(daemon, '/api/mcp');
      assert.equal(reply.status, 200);
      const { agents } = await reply.json();
      const observed = id => agents.find(agent => agent.agent === id).servers.map(server => server.name);
      assert.deepEqual(observed('codex'), []);
      assert.deepEqual(observed('codex-fixture'), ['explicit-fixture']);
    } finally {
      await daemon.stop();
    }
  `;
  const child = spawnSync(process.execPath, ['--input-type=module', '--eval', program], {
    env: { ...process.env, CODEX_HOME: ambient }, encoding: 'utf8', timeout: 35_000,
  });
  assert.equal(child.status, 0, child.error?.message ?? child.stdout + child.stderr);
});
