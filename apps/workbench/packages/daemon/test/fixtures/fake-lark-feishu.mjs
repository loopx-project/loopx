#!/usr/bin/env node
// Scriptable lark-cli boundary: no network, credentials, or real bot configuration.
import { appendFileSync, readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';

// Minimal valid 1x1 PNG for image download fixtures.
const SAMPLE_PNG_BASE64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

const args = process.argv.slice(2);
const config = () => JSON.parse(readFileSync(process.env.FAKE_LARK_CONFIG, 'utf8'));
// Creation names a new profile; selecting that profile before it exists would fail.
const creating = args.join(' ') === 'config init --new --name loopx-workbench';
const command = creating ? args : args.slice(2);
const loggingIn = command.join(' ') === 'auth login --domain im';
const streaming = command[0] === 'event' || command[0] === 'config' || loggingIn;
const input = streaming ? '' : readFileSync(0, 'utf8');
const calls = () => readFileSync(process.env.FAKE_LARK_LOG, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line));
appendFileSync(
  process.env.FAKE_LARK_LOG,
  JSON.stringify({
    args,
    input,
    cwd: process.cwd(),
    pid: process.pid,
    credentials: Object.keys(process.env).filter(key => key.startsWith('LOOPX_WORKBENCH_') || key.startsWith('LOOCHAT_')),
  }) + '\n',
);
const output = value => process.stdout.write(JSON.stringify(value) + '\n');
const fail = (msg = 'untrusted CLI diagnostics must not leak') => {
  process.stderr.write(`${msg}\n`);
  process.exitCode = 1;
};
const flagValue = (name) => {
  const idx = command.indexOf(name);
  return idx >= 0 && idx + 1 < command.length ? command[idx + 1] : '';
};

const c = config();

if (!creating && (args[0] !== '--profile' || args[1] !== 'loopx-workbench')) {
  process.stderr.write('expected --profile loopx-workbench before command\n');
  process.exitCode = 2;
} else if (command[0] === 'auth' && command[1] === 'status') {
  if (c.authFail) fail();
  else if (c.authTimeout) setTimeout(() => process.exit(0), 30_000);
  else {
    output({
      appId: c.configured === false ? '' : 'cli_fixture_app',
      identities: {
        bot: { available: c.ready !== false, verified: c.verified !== false },
        user: { available: c.userAvailable !== false, openId: c.openId ?? 'ou_owner' },
      },
    });
  }
} else if (loggingIn) {
  process.stdout.write('Open https://example.invalid/authorize?fixture=login to confirm your identity.\n');
  const finish = () => {
    const latest = config();
    if (latest.loginExit) { fail(); process.exitCode = latest.loginExit; return; }
    const user = { userAvailable: latest.loginNoUser !== true, openId: latest.loginOpenId ?? latest.openId ?? 'ou_owner' };
    writeFileSync(process.env.FAKE_LARK_CONFIG, JSON.stringify({ ...latest, ...user }));
    output(user);
  };
  if (c.loginWait) {
    const timer = setInterval(() => { if (config().loginFinish) { clearInterval(timer); finish(); } }, 20);
  } else setTimeout(finish, c.loginDelayMs ?? 250);
} else if (command.join(' ') === 'config init --new --name loopx-workbench') {
  process.stdout.write('Open https://example.invalid/authorize?fixture=loopx-workbench to create the bot.\n');
  const finish = () => {
    const latest = config();
    if (latest.setupExit) { fail(); return; }
    writeFileSync(process.env.FAKE_LARK_CONFIG, JSON.stringify({ ...latest, configured: true }));
    output({ configured: true });
  };
  if (c.setupWait) {
    const timer = setInterval(() => { if (config().setupFinish) { clearInterval(timer); finish(); } }, 20);
  } else setTimeout(finish, c.setupDelayMs ?? 250);
} else if (command.slice(0, 3).join(' ') === 'event consume im.message.receive_v1') {
  if (command.includes('--dry-run')) {
    const preconditions = [
      { name: 'console_event_published', status: c.mode === 'console-off' ? 'blocked' : 'ok' },
      { name: 'credentials_available', status: c.mode === 'unavailable' ? 'missing' : 'ok' },
    ];
    output({ data: { decision: { status: preconditions.every(row => row.status === 'ok') ? 'ready' : 'blocked', preconditions } } });
  } else if (c.mode === 'busy-elsewhere') {
    process.stderr.write('another event bus is already connected\n');
    process.exitCode = 1;
  } else {
    process.stderr.write('ready\n');
    let offset = 0;
    // Appending NDJSON lets tests deliver replies and recalls after observing outbound messages.
    setInterval(() => {
      const script = readFileSync(process.env.FAKE_LARK_EVENTS, 'utf8');
      const end = script.lastIndexOf('\n') + 1;
      if (end > offset) {
        const chunk = script.slice(offset, end);
        offset = end;
        for (const line of chunk.split('\n')) {
          if (!line) continue;
          let isCardAction = false;
          try {
            const parsed = JSON.parse(line);
            if (parsed && (parsed.type === 'card.action.trigger' || parsed.header?.event_type === 'card.action.trigger')) {
              isCardAction = true;
            }
          } catch {
            // Pass invalid JSON lines through to test consumer resilience.
          }
          if (!isCardAction) process.stdout.write(line + '\n');
        }
      }
    }, 15);
  }
} else if (command.slice(0, 3).join(' ') === 'event consume card.action.trigger') {
  if (c.cardConsumerUnsupported) {
    process.stderr.write('unknown EventKey: card.action.trigger\n');
    process.exitCode = 2;
  } else {
    process.stderr.write('ready\n');
    let offset = 0;
    setInterval(() => {
      const script = readFileSync(process.env.FAKE_LARK_EVENTS, 'utf8');
      const end = script.lastIndexOf('\n') + 1;
      if (end > offset) {
        const chunk = script.slice(offset, end);
        offset = end;
        for (const line of chunk.split('\n')) {
          if (!line) continue;
          try {
            const parsed = JSON.parse(line);
            if (parsed && (parsed.type === 'card.action.trigger' || parsed.header?.event_type === 'card.action.trigger')) {
              process.stdout.write(line + '\n');
            }
          } catch {
            // Ignore malformed lines on card stream.
          }
        }
      }
    }, 15);
  }
} else if (command[0] === 'im' && ['+messages-reply', '+messages-send'].includes(command[1])) {
  const isInteractive = flagValue('--msg-type') === 'interactive';
  const attempts = calls().filter(call => call.args[3] === command[1]).length;
  if (c.replyTimeout) {
    setTimeout(() => process.exit(0), 30_000);
  } else if (isInteractive && c.sensitiveReject && !input.includes('受限提示')) {
    fail('code 230028 EMAIL_ADDRESS rejected by content audit');
  } else if (isInteractive && c.cardReject) {
    fail('invalid card payload (200621)');
  } else if (c.replyFail || attempts <= (c.replyFailures ?? 0)) {
    fail();
  } else {
    const key = flagValue('--idempotency-key') || `auto-${attempts}`;
    output({ data: { message_id: `om_${createHash('sha1').update(key).digest('hex').slice(0, 20)}` } });
  }
} else if (command[0] === 'api' && command[1] === 'PATCH' && /^\/open-apis\/im\/v1\/messages\/om_[\w-]+$/.test(command[2] ?? '')) {
  if (c.patchFail) fail('patch failed');
  else output({ code: 0, msg: 'success' });
} else if (command[0] === 'api' && command[1] === 'POST' && command[2] === '/open-apis/interactive/v1/card/update') {
  if (c.cardUpdateFail) fail('card update token expired');
  else output({ code: 0, msg: 'success' });
} else if (command[0] === 'im' && command[1] === '+messages-resources-download') {
  const key = flagValue('--file-key');
  const outRel = flagValue('--output') || `./${key}.png`;
  const delayMs = Number(c.downloadDelays?.[key] ?? c.downloadDelayMs ?? 0);
  const finish = () => {
    const latest = config();
    if (latest.downloadFail || latest.downloadFails?.[key]) {
      fail('download failed');
      return;
    }
    if (outRel.startsWith('/') || outRel.includes('..')) {
      fail('unsafe file path');
      return;
    }
    const b64 = latest.images?.[key] ?? SAMPLE_PNG_BASE64;
    const bytes = Buffer.from(b64, 'base64');
    const target = resolve(process.cwd(), outRel);
    writeFileSync(target, bytes);
    output({ ok: true, data: { saved_path: outRel, size_bytes: bytes.length } });
  };
  if (delayMs > 0) setTimeout(finish, delayMs);
  else finish();
} else if (command.slice(0, 3).join(' ') === 'im reactions create') {
  output({ data: { reaction_id: 'reaction_fixture' } });
} else {
  process.stderr.write('unsupported fixture command\n');
  process.exitCode = 2;
}
