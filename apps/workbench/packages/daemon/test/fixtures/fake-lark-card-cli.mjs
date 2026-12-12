#!/usr/bin/env node
// lark-cli that takes cards. Its help names --content; a card must be JSON. Content with an email
// address is refused the way Feishu refuses it (230028), and so is anything carrying the `refuse` marker.
// `refuseQuietly` turns its marker away with no code to tell why, as a CLI that does not print the platform's would.
// `sendTimeouts` is how many sends hang first, the way a CLI does while the network is down; the rest go through.
import { appendFileSync, readFileSync } from 'node:fs';
const args = process.argv.slice(2);
const config = JSON.parse(readFileSync(process.env.FAKE_LARK_CONFIG, 'utf8'));
const input = readFileSync(0, 'utf8');
const cardAt = args.indexOf('--content');
const card = cardAt === -1 ? '' : args[cardAt + 1];
appendFileSync(process.env.FAKE_LARK_LOG, JSON.stringify({ args, input, credentials: Object.keys(process.env).filter(k => k.startsWith('LOOPX_WORKBENCH_') || k.startsWith('LOOCHAT_')) }) + '\n');
// This call included, as it is already in the log.
const sends = readFileSync(process.env.FAKE_LARK_LOG, 'utf8').split('\n').filter(Boolean).map(line => JSON.parse(line)).filter(call => call.args[1] === '+messages-send').length;
if (args[0] === 'help') {
  process.stdout.write(config.cards === false
    ? 'Flags:\n      --markdown string   markdown text\n'
    : 'Flags:\n      --content string     message content JSON\n      --msg-type string     text|post|interactive\n      --markdown string     markdown text\n');
} else if (args[0] === 'auth') {
  process.stdout.write(JSON.stringify({ identities: { bot: { available: config.ready !== false }, user: { available: true, openId: 'test-recipient' } } }));
} else if (args[0] === 'im' && args[1] === '+messages-send') {
  if (cardAt !== -1) { try { JSON.parse(card); } catch { process.stderr.write('card is not JSON\n'); process.exitCode = 2; } }
  const email = /[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/.test(card + input);
  if (!process.exitCode) {
    if (sends <= (config.sendTimeouts ?? 0)) setTimeout(() => process.exit(0), 30000);
    else if (config.rejectCards && cardAt !== -1) { process.stderr.write('this CLI does not take cards\n'); process.exitCode = 1; }
    else if (email || (config.refuse && (card + input).includes(config.refuse))) {
      process.stderr.write(JSON.stringify({ ok: false, error: { type: 'api', code: 230028, msg: email ? 'EMAIL_ADDRESS' : 'content audit' } }));
      process.exitCode = 1;
    } else if (config.refuseQuietly && (card + input).includes(config.refuseQuietly)) { process.stderr.write('the platform would not take this message\n'); process.exitCode = 1; }
    else process.stdout.write('{}');
  }
} else { process.stderr.write('unsupported fixture command\n'); process.exitCode = 2; }
