import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import type { AgentAdapter, TurnInput } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import { extractQuotedImages, resolveQuotedImages } from '../src/quoted-images.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { askedText } from '../src/util.js';

const PNG_1X1 = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX2kAAAAASUVORK5CYII=',
  'base64',
);
const SVG_SAMPLE = '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>';

function makeAdapter(acceptsImages: boolean, seen: TurnInput[], models: Array<{ id: string; label: string; images?: boolean }> = []): AgentAdapter {
  return {
    label: acceptsImages ? 'Vision' : 'TextOnly',
    available: async () => true,
    capabilities: { resume: false, approvals: false, permissionModes: [], effortLevels: [], images: acceptsImages, deleteSession: false, history: false, fork: false },
    resumeCommand: (id: string) => `echo ${id}`,
    async commands() { return []; },
    async models() { return models; },
    async start() {
      return {
        agentSessionId: 'sess-1',
        async prompt(input: TurnInput, hooks: { emit(e: { type: string; data: Record<string, unknown> }): void }) {
          seen.push(input);
          hooks.emit({ type: 'message.delta', data: { text: 'ok' } });
          return { stopReason: 'end_turn' };
        },
        async cancel() {},
        async close() {},
      };
    },
  } as unknown as AgentAdapter;
}

const wait = async (check: () => boolean, timeout = 10000) => {
  const until = Date.now() + timeout;
  while (!check()) {
    if (Date.now() > until) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 15));
  }
};

test('extractQuotedImages reads only leading note blocks, deduplicates refs, and classifies attachment/file/url', () => {
  const id = '11111111-2222-3333-4444-555555555555';
  const text = [
    '[注释 1]',
    '图片：docs/overview.png',
    '评论：看左下角',
    '',
    '[注释 2]',
    `图片：attachment:${id}`,
    '',
    '[注释 3]',
    '图片：docs/overview.png',
    '',
    '[注释 4]',
    '图片：https://example.com/a.png',
    '',
    '正文里提到 图片：not-a-note.png 不应解析',
  ].join('\n');

  assert.deepEqual(extractQuotedImages(text), [
    { kind: 'file', path: 'docs/overview.png', raw: 'docs/overview.png' },
    { kind: 'attachment', id, raw: `attachment:${id}` },
    { kind: 'url', url: 'https://example.com/a.png', raw: 'https://example.com/a.png' },
  ]);
});

test('a passage noted from another thread, with its source line, does not hide the image noted after it', () => {
  const text = [
    '[注释 1]',
    '来源：另一个会话，原文和上下文用 loopx-context history thread-1 --turn turn-1 读',
    '> 上个会话里的一段话',
    '评论：接着这个说',
    '',
    '[注释 2]',
    '图片：docs/overview.png',
    '',
    '正文',
  ].join('\n');

  assert.deepEqual(extractQuotedImages(text), [{ kind: 'file', path: 'docs/overview.png', raw: 'docs/overview.png' }]);
});

test('askedText handles image notes cleanly for titles and previews', () => {
  assert.equal(askedText('[注释 1]\n图片：docs/metrics/overview-q4.png\n\n核对这个数字'), '核对这个数字');
  assert.equal(askedText('[注释 1]\n图片：docs/metrics/overview-q4.png\n评论：这里口径不对'), '这里口径不对');
  assert.equal(askedText('[注释 1]\n图片：docs/metrics/overview-q4.png'), 'overview-q4.png');
  assert.equal(askedText('[注释 1]\n图片：attachment:11111111-2222-3333-4444-555555555555'), '图片');
});

test('resolveQuotedImages degrades for non-vision models, SVGs and missing files while rewriting attachment refs', () => {
  const id = '11111111-2222-3333-4444-555555555555';
  const input = `[注释 1]\n图片：attachment:${id}\n\n[注释 2]\n图片：diagram.svg\n\n正文：图片：attachment:${id}`;
  const out = resolveQuotedImages(input, {
    canSee: false,
    existingCount: 0,
    readAttachment: () => ({ data: PNG_1X1.toString('base64'), mimeType: 'image/png', path: '/data/att.png' }),
    readFileImage: () => ({ path: '/cwd/diagram.svg', mimeType: 'image/svg+xml', size: SVG_SAMPLE.length }),
  });
  assert.deepEqual(out.images, []);
  assert.ok(out.text.includes('[注释 1]\n图片：/data/att.png'));
  assert.ok(out.text.endsWith(`正文：图片：attachment:${id}`), 'body text is never rewritten');
});

test('ThreadManager attaches quoted local & sent images for vision models without duplicating stored turn images, and degrades for text-only models', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'calli-quoted-img-'));
  const cwd = join(dir, 'work');
  mkdirSync(cwd, { recursive: true });
  writeFileSync(join(cwd, 'shot.png'), PNG_1X1);
  writeFileSync(join(cwd, 'vector.svg'), SVG_SAMPLE);

  const visionSeen: TurnInput[] = [];
  const textSeen: TurnInput[] = [];
  const store = new Store(dir);
  const attachments = new AttachmentStore(dir);
  const manager = new ThreadManager(
    store,
    new Map([
      ['vision', makeAdapter(true, visionSeen, [{ id: 'vision-1', label: 'Vision 1', images: true }, { id: 'blind-1', label: 'Blind 1', images: false }])],
      ['textonly', makeAdapter(false, textSeen)],
    ]),
    [cwd],
    attachments,
  );

  try {
    const tVision = await manager.createThread({ agent: 'vision', cwd });
    const saved = attachments.save(tVision.id, [{ data: PNG_1X1.toString('base64'), mimeType: 'image/png' }]);
    const attId = saved.stored[0].id;
    const attPath = saved.images[0].path!;

    const msg = `[注释 1]\n图片：shot.png\n评论：左边偏暗\n\n[注释 2]\n图片：attachment:${attId}\n\n[注释 3]\n图片：vector.svg\n\n帮我对比这两张图`;
    const started = await manager.startTurn(tVision.id, { text: msg, fromUser: true });
    assert.ok('turnId' in started);
    await wait(() => manager.threadView(tVision.id).status !== 'running');

    assert.equal(visionSeen.length, 1);
    assert.equal(visionSeen[0].images.length, 2, 'bitmap file + sent attachment passed to vision model, SVG skipped');
    assert.equal(visionSeen[0].images[0].path, join(cwd, 'shot.png'));
    assert.equal(visionSeen[0].images[1].path, attPath);
    assert.ok(visionSeen[0].text.includes(`图片：${attPath}`), 'attachment ref expanded to disk path for agent');

    const startEv = store.listEventsOfType(tVision.id, 'turn.started')[0];
    assert.equal(startEv.data.images, undefined, 'quoted images are not duplicated into stored turn attachments');
    assert.equal(startEv.data.displayText, msg, 'displayText preserves attachment ref for thumbnail rendering');

    // Vision adapter with a text-only model selected: degrades to path note without 400
    const tBlindModel = await manager.createThread({ agent: 'vision', cwd, model: 'blind-1' });
    const started3 = await manager.startTurn(tBlindModel.id, { text: '[注释 1]\n图片：shot.png\n\n仅看路径', fromUser: true });
    assert.ok('turnId' in started3);
    await wait(() => manager.threadView(tBlindModel.id).status !== 'running');
    assert.equal(visionSeen.length, 2);
    assert.equal(visionSeen[1].images.length, 0, 'text-only model receives no vision payload');

    // Text-only adapter: must succeed without 400 and deliver zero image payloads
    const tText = await manager.createThread({ agent: 'textonly', cwd });
    const started2 = await manager.startTurn(tText.id, { text: '[注释 1]\n图片：shot.png\n\n帮我看路径', fromUser: true });
    assert.ok('turnId' in started2);
    await wait(() => manager.threadView(tText.id).status !== 'running');
    assert.equal(textSeen.length, 1);
    assert.equal(textSeen[0].images.length, 0);
    assert.ok(textSeen[0].text.includes('图片：shot.png'));
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
