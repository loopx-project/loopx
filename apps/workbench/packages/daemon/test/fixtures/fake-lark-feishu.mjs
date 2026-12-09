#!/usr/bin/env node
// Scriptable lark-cli boundary: no network, credentials, or real bot configuration.
// It keeps to the argument contract of lark-cli 1.0.65, where only `api --data -` and `--params -`
// read stdin. The typed `im +messages-reply --content -` and `--markdown -` declare no input source:
// `-` stays a literal there, so piping a card into one fails or sends the single character "-".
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
const joined = command.join(' ');
const loggingIn = joined === 'auth login --domain im';
const streaming = (command[0] === 'event' && command[1] === 'consume') || command[0] === 'config' || loggingIn;
const flagValue = (name) => {
  const idx = command.indexOf(name);
  return idx >= 0 && idx + 1 < command.length ? command[idx + 1] : '';
};
// As in the real CLI, a flag takes stdin only when it is an input source and is given exactly "-".
const stdinFlag = command[0] === 'api' && [['--data'], ['--params']].find(([name]) => flagValue(name) === '-')?.[0];
const input = stdinFlag ? readFileSync(0, 'utf8') : '';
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
const envelope = value => process.stdout.write(JSON.stringify(value, null, 2) + '\n');
const fail = (msg = 'untrusted CLI diagnostics must not leak') => {
  process.stderr.write(`${msg}\n`);
  process.exitCode = 1;
};
// The real CLI prints one error object on stderr; the exit code tells validation from an API failure.
const errorOut = (error, code) => {
  process.stderr.write(JSON.stringify({ ok: false, identity: 'bot', error }, null, 2) + '\n');
  process.exitCode = code;
};
const validation = (message, param) => errorOut({ type: 'validation', subtype: 'invalid_argument', message, ...(param ? { param } : {}) }, 2);
const apiFailure = (code, message, extra = {}) => errorOut({ type: 'api', subtype: 'unknown', code, message, ...extra }, 1);

const c = config();

const parseJson = text => {
  try { return JSON.parse(text); } catch { return undefined; }
};
const isCard = value => value && typeof value === 'object' && !Array.isArray(value) && value.schema === '2.0'
  && value.body && Array.isArray(value.body.elements);
// What each message type carries in `content`, as the Feishu API checks it.
const contentMatches = (msgType, content) => {
  const parsed = typeof content === 'string' ? parseJson(content) : undefined;
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return false;
  if (msgType === 'interactive') return isCard(parsed);
  if (msgType === 'text') return typeof parsed.text === 'string';
  if (msgType === 'post') return Object.values(parsed).some(locale => locale && Array.isArray(locale.content));
  return true;
};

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
} else if (command[0] === 'event' && command[1] === 'schema') {
  // lark-cli 1.0.65 prints these properties and no more; 1.0.69 adds reply_to and root_id.
  if (command[2] !== 'im.message.receive_v1') validation(`unknown EventKey: ${command[2]} - run 'lark-cli event list' to see available keys`);
  else {
    const string = { type: 'string' };
    const properties = {
      type: string, event_id: string, timestamp: string, id: string, message_id: string, create_time: string,
      chat_id: string, chat_type: { type: 'string', enum: ['p2p', 'group'] }, message_type: string, sender_id: string, content: string,
      ...(c.legacyEventSchema ? {} : { sender_type: string, root_id: string, reply_to: string }),
    };
    const schema = { type: 'object', properties };
    if (command.includes('--json')) output({ key: command[2], resolved_output_schema: schema, jq_root_path: '.' });
    else process.stdout.write(`Key:         ${command[2]}\n\nOutput Schema:\n${JSON.stringify(schema, null, 2)}\n`);
  }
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
    // Appending NDJSON lets tests deliver further events after observing outbound messages.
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
} else if (command[0] === 'api') {
  const method = command[1];
  const path = command[2] ?? '';
  const rest = command.slice(3);
  // Every other flag of the real `api` command is irrelevant here; one this fixture does not know is a contract break.
  for (let i = 0; i < rest.length; i++) {
    if (!rest[i].startsWith('-')) continue;
    if (['--as', '--data', '--params'].includes(rest[i])) { i++; continue; }
    validation(`unknown flag "${rest[i]}" for "lark-cli api"`, rest[i]);
  }
  const body = input ? parseJson(input) : undefined;
  if (stdinFlag === '--data' && !input.trim()) validation('stdin is empty (did you forget to pipe input?)', '--data');
  else if (stdinFlag === '--data' && body === undefined) validation('--data invalid JSON format', '--data');
  else if (process.exitCode) {
    // Flag error already reported.
  } else if (method === 'GET' && /^\/open-apis\/im\/v1\/messages\/om_[\w-]+$/.test(path)) {
    // The lookup an older CLI needs for the message a reply quotes.
    if (c.lookupFail) apiFailure(230002, 'message not found or not visible to the bot');
    else if (c.lookupTimeout) setTimeout(() => process.exit(0), 30_000);
    else if (c.lookupGarbage) process.stdout.write('not json');
    else {
      const id = path.split('/').at(-1);
      const parent = c.messageParents?.[id];
      output({
        ok: true, identity: 'bot',
        data: { items: [{ message_id: id, msg_type: 'text', chat_id: 'oc_private', deleted: false, body: { content: '{"text":"quoted words"}' }, ...(parent ? { parent_id: parent } : {}) }] },
      });
    }
  } else if (method === 'PATCH' && /^\/open-apis\/im\/v1\/messages\/om_[\w-]+$/.test(path)) {
    if (typeof body?.content !== 'string' || !isCard(parseJson(body.content))) validation('--data must carry {"content": "<card 2.0 JSON>"}', '--data');
    else if (c.rejectAnswerPatch && ['已完成', '未完成', '已停止', '已中断'].includes(parseJson(body.content).header?.text_tag_list?.[0]?.text?.content)) apiFailure(230001, 'The request body contains invalid parameter(s)', { invalid_params: [{ field: 'content', reason: 'answer card rejected' }] });
    else if (c.patchFail) apiFailure(230001, 'The request body contains invalid parameter(s)', { invalid_params: [{ field: 'content', reason: 'fixture patch failure' }] });
    else envelope({ ok: true, identity: 'bot', data: {} });
  } else if (method === 'POST' && path === '/open-apis/interactive/v1/card/update') {
    if (typeof body?.token !== 'string' || !isCard(body.card)) validation('--data must carry {"token": "...", "card": <card 2.0 JSON>}', '--data');
    else if (c.cardUpdateFail) apiFailure(230001, 'The request body contains invalid parameter(s)', { invalid_params: [{ field: 'card', reason: 'token expired' }] });
    else {
      // A slow platform lets a test send a second click while the first is still being handled.
      if (c.cardUpdateDelayMs) await new Promise(resolveDelay => setTimeout(resolveDelay, Number(c.cardUpdateDelayMs)));
      envelope({ ok: true, identity: 'bot', data: {} });
    }
  } else if (method === 'POST' && /^\/open-apis\/im\/v1\/messages\/om_[\w-]+\/reply$/.test(path)) {
    const attempts = calls().filter(call => call.args[2] === 'api' && call.args[3] === 'POST' && /\/reply$/.test(call.args[4] ?? '')).length;
    if (typeof body?.msg_type !== 'string' || !contentMatches(body.msg_type, body.content)) validation('--data must carry {"msg_type": "...", "content": "<JSON string of that type>"}', '--data');
    else if (c.replyTimeout) setTimeout(() => process.exit(0), 30_000);
    else if (body.msg_type === 'interactive' && c.sensitiveReject && !body.content.includes('受限提示')) apiFailure(230028, 'The request body contains invalid parameter(s)', { invalid_params: [{ field: 'content', reason: 'EMAIL_ADDRESS' }] });
    else if (body.msg_type === 'interactive' && c.cardReject) apiFailure(200621, 'card content rejected by the fixture');
    else if (c.replyFail || attempts <= (c.replyFailures ?? 0)) fail();
    else output({ ok: true, identity: 'bot', data: { message_id: `om_${createHash('sha1').update(body.uuid ?? `auto-${attempts}`).digest('hex').slice(0, 20)}`, chat_id: 'oc_private' } });
  } else if (method === 'POST' && path === '/open-apis/im/v1/messages') {
    const params = flagValue('--params') ? parseJson(flagValue('--params')) : undefined;
    if (params?.receive_id_type !== 'open_id' || typeof body?.receive_id !== 'string' || !body.receive_id.startsWith('ou_') || !contentMatches(body.msg_type, body.content)) validation('--params must set receive_id_type and --data must carry the matching receive_id, msg_type and content', '--data');
    else envelope({ ok: true, identity: 'bot', data: { message_id: `om_${createHash('sha1').update(body.uuid ?? 'auto').digest('hex').slice(0, 20)}`, chat_id: 'oc_private' } });
  } else validation(`unsupported fixture endpoint: ${method} ${path}`);
} else if (command[0] === 'im' && ['+messages-reply', '+messages-send'].includes(command[1])) {
  // lark-cli 1.0.65: none of these flags is an input source, so `-` is validated like any other value.
  const content = flagValue('--content');
  const markdown = flagValue('--markdown');
  const literal = content || markdown;
  if (command[1] === '+messages-reply' && !/^om_[\w-]+$/.test(flagValue('--message-id'))) validation('--message-id is required (om_xxx)', '--message-id');
  else if (!literal) validation('one of --content/--text/--markdown/... is required');
  else if (content && parseJson(content) === undefined) validation(`--content is not valid JSON: ${content}`, '--content');
  else output({ ok: true, identity: 'bot', data: { message_id: `om_${createHash('sha1').update(flagValue('--idempotency-key') || 'auto').digest('hex').slice(0, 20)}`, chat_id: 'oc_private', literal } });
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
