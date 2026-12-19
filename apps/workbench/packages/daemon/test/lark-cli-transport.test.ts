import test, { type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  LarkCliError,
  LarkCliTransport,
  execLarkCli,
  isValidLarkProfile,
  larkProcessEnv,
  normalizeLarkProfile,
} from '../src/lark/cli-transport.js';

function fixture(t: TestContext, source: string) {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-lark-transport-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const executable = join(dir, 'lark-cli');
  const log = join(dir, 'calls.jsonl');
  writeFileSync(executable, `#!/usr/bin/env node\n${source}`, { mode: 0o755 });
  writeFileSync(log, '');
  return { dir, executable, log };
}

function calls(log: string): Array<{ args: string[]; input: string; env: NodeJS.ProcessEnv }> {
  return readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(line => JSON.parse(line));
}

const recorder = `
import { appendFileSync, readFileSync } from 'node:fs';
const args = process.argv.slice(2);
const input = readFileSync(0, 'utf8');
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify({
  args, input,
  env: Object.fromEntries(Object.entries(process.env).filter(([key]) => key.startsWith('LOOPX_WORKBENCH_') || key.startsWith('LOOCHAT_') || key.startsWith('LARKSUITE_CLI_'))),
}) + '\\n');
if (args.includes('email-reject')) { process.stderr.write('230028 EMAIL_ADDRESS sensitive-token-marker'); process.exit(1); }
if (args.includes('card-reject')) { process.stderr.write('unknown flag: --bad-card sensitive-token-marker'); process.exit(1); }
if (args.includes('slow')) { setTimeout(() => process.exit(0), 30_000); }
else process.stdout.write('ok');
`;

test('execLarkCli prepends a validated profile, scrubs daemon secrets and passes stdin', async t => {
  const { executable, log } = fixture(t, recorder);
  const result = await execLarkCli(['im', '+send'], {
    executable,
    input: 'message-body',
    env: {
      ...process.env,
      FAKE_LARK_LOG: log,
      LOOPX_WORKBENCH_TOKEN: 'must-not-cross',
      LOOCHAT_TOOLS_KEY: 'must-not-cross-either',
    },
  });
  assert.equal(result, 'ok');
  const [call] = calls(log);
  assert.deepEqual(call.args, ['im', '+send']);
  assert.equal(call.input, 'message-body');
  assert.equal(call.env.LARKSUITE_CLI_NO_UPDATE_NOTIFIER, '1');
  assert.equal(call.env.LARKSUITE_CLI_NO_SKILLS_NOTIFIER, '1');
  assert.equal(call.env.LOOPX_WORKBENCH_TOKEN, undefined);
  assert.equal(call.env.LOOCHAT_TOOLS_KEY, undefined);

  await execLarkCli(['auth', 'status'], { executable, profile: 'workbench.test-1_x', env: { ...process.env, FAKE_LARK_LOG: log } });
  assert.deepEqual(calls(log)[1].args.slice(0, 2), ['--profile', 'workbench.test-1_x']);
  assert.equal(larkProcessEnv({ env: { LOOPX_WORKBENCH_X: '1' } }).env.LOOPX_WORKBENCH_X, undefined);
});

test('profile grammar rejects flag injection, whitespace, paths and overlong names', () => {
  for (const profile of ['--help', '-x', 'two words', ' with-space', 'a/b', '..', 'a'.repeat(81)]) {
    assert.equal(isValidLarkProfile(profile), false, profile);
    assert.throws(() => normalizeLarkProfile(profile), /invalid_lark_profile/);
  }
  assert.equal(isValidLarkProfile('A.z_9-'), true);
});

test('invalid profiles never spawn a CLI process', async t => {
  const { executable, log } = fixture(t, recorder);
  await assert.rejects(execLarkCli(['auth', 'status'], { executable, profile: '--help', env: { ...process.env, FAKE_LARK_LOG: log } }), /invalid_lark_profile/);
  assert.equal(calls(log).length, 0);
});

test('typed failures expose only closed classes, never stderr or tokens', async t => {
  const { executable, log } = fixture(t, recorder);
  const env = { ...process.env, FAKE_LARK_LOG: log };
  await assert.rejects(
    execLarkCli(['email-reject'], { executable, env }),
    error => error instanceof LarkCliError && error.kind === 'content_rejected' && error.message === 'content_rejected',
  );
  await assert.rejects(
    execLarkCli(['card-reject'], { executable, env }),
    error => error.kind === 'card_rejected' && !error.message.includes('sensitive-token-marker'),
  );
  await assert.rejects(
    execLarkCli(['slow'], { executable, env, timeoutMs: 60 }),
    error => error.kind === 'timeout' && error.message === 'timeout',
  );
  await assert.rejects(
    execLarkCli(['auth', 'status'], { executable: '/definitely-missing-lark-cli', env }),
    error => error.kind === 'cli_missing' && error.message === 'cli_missing',
  );
});

test('identity status caches success for 30s and failure for 5s per executable/profile', async t => {
  const { executable, log, dir } = fixture(t, `
import { appendFileSync, readFileSync } from 'node:fs';
const args = process.argv.slice(2);
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify({ args }) + '\\n');
const mode = readFileSync(process.env.FAKE_LARK_MODE, 'utf8');
if (mode === 'fail') { process.stderr.write('sensitive auth failure'); process.exit(1); }
if (mode === 'invalid') { process.stdout.write('not-json'); process.exit(0); }
process.stdout.write(JSON.stringify({ appId: 'app_test', identities: {
  bot: { available: true, verified: true },
  user: { available: true, verified: true, openId: 'ou_test' },
} }));
`);
  const mode = join(dir, 'mode');
  writeFileSync(mode, 'ok');
  let now = 10_000;
  const transport = new LarkCliTransport({ executable, env: { ...process.env, FAKE_LARK_LOG: log, FAKE_LARK_MODE: mode } });
  const read = (profile: string) => transport.readIdentity({ profile, now: () => now });
  const first = await read('p');
  assert.deepEqual(first, {
    cli: true, configured: true, appId: 'app_test', botReady: true, userOpenId: 'ou_test', profile: 'p', reason: null,
  });
  await read('p');
  assert.equal(calls(log).length, 1, 'second read used the successful cache');
  now += 30_001;
  await read('p');
  assert.equal(calls(log).length, 2, 'success expired at 30s');
  transport.invalidateIdentityCache('p');
  await read('p');
  assert.equal(calls(log).length, 3, 'explicit invalidation forces a probe');

  writeFileSync(mode, 'fail');
  const failed = await read('q');
  assert.equal(failed.cli, true);
  assert.equal(failed.reason, 'cli_failed');
  writeFileSync(mode, 'ok');
  await read('q');
  assert.equal(calls(log).filter(call => call.args.includes('q')).length, 1, 'failure cached for 5s');
  now += 5_001;
  const recovered = await read('q');
  assert.equal(recovered.appId, 'app_test');
  assert.equal(calls(log).filter(call => call.args.includes('q')).length, 2);
});
