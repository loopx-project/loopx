import { test } from 'node:test';
import assert from 'node:assert/strict';
import type { TestContext } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { OriginalConversationComposer } from '../src/components/OriginalConversationComposer.js';
import { OriginalConversations } from '../src/components/OriginalConversations.js';
import { SentNotes } from '../src/components/NoteMarks.js';
import { MessageMore } from '../src/components/MessageActions.js';
import { IconCopy, IconFork, IconPaperclip, IconQuote, IconSparkle } from '../src/components/icons.js';
import type { PreparedImage } from '../src/images.js';
import { t } from '../src/i18n/index.js';

const IMG_PNG_BASE64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
const DATA_URL = `data:image/png;base64,${IMG_PNG_BASE64}`;

const makePrepared = (id: string): PreparedImage => ({
  id,
  name: `${id}.png`,
  data: IMG_PNG_BASE64,
  mimeType: 'image/png',
  previewUrl: `blob:mock/${id}`,
});

const target = {
  executorId: 'codex' as const,
  requiredMode: 'workspace_write' as const,
  sessionId: 'loop-s1',
  goalId: 'goal-1',
  agentId: 'builder',
  instance: 'inst-1',
  updatedAt: null,
};

function stubBrowserStorage(ctx: TestContext) {
  const session = new Map<string, string>();
  const local = new Map<string, string>();
  const prevSession = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const prevLocal = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => session.get(k) ?? null,
      setItem: (k: string, v: string) => session.set(k, v),
      removeItem: (k: string) => session.delete(k),
    },
  });
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {
      getItem: (k: string) => local.get(k) ?? null,
      setItem: (k: string, v: string) => local.set(k, v),
      removeItem: (k: string) => local.delete(k),
    },
  });
  const prevRevoke = URL.revokeObjectURL;
  const revoked: string[] = [];
  URL.revokeObjectURL = (url: string) => { revoked.push(url); };
  ctx.after(() => {
    URL.revokeObjectURL = prevRevoke;
    if (prevSession) Object.defineProperty(globalThis, 'sessionStorage', prevSession);
    else Reflect.deleteProperty(globalThis, 'sessionStorage');
    if (prevLocal) Object.defineProperty(globalThis, 'localStorage', prevLocal);
    else Reflect.deleteProperty(globalThis, 'localStorage');
  });
  return { revoked };
}

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map((c) => textOf(c as ReactTestInstance | string)).join('');
}

const sessionMeta = (sessionId: string, inputImages: boolean) => ({
  session_id: sessionId,
  goal_id: 'goal-1',
  managed_agent_id: 'builder',
  agent_id: 'codex',
  goal_instance_id: 'inst-1',
  channel_id: 'agent.builder',
  session_mode: 'managed_runtime',
  status: 'active',
  required_mode: 'workspace_write',
  input_images: inputImages,
});

const directoryResp = (sessionId: string, inputImages: boolean) => Response.json({
  ok: true,
  schema_version: 'loopx_chat_session_list_v1',
  goal_id: 'goal-1',
  managed_agent_id: 'builder',
  goal_instance_id: 'inst-1',
  sessions: [sessionMeta(sessionId, inputImages)],
});

test('OriginalConversations renders Loop user notes with SentNotes, links attached thumbnails, and exposes Calli-style reply actions without fork/context', async (ctx) => {
  stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const askedSteward: string[] = [];

  ctx.mock.method(globalThis, 'fetch', async (input: unknown) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/chat/sessions')) return directoryResp('loop-s1', true);
    if (path.endsWith('/chat/sessions/loop-s1')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionMeta('loop-s1', true),
        messages: [
          {
            message_id: 'u1',
            role: 'user',
            text: '[注释 1]\n附图：图片 1\n> 按钮间距偏宽\n评论：收紧到 4px\n\n帮我调整好',
            attachments: [{ name: 'shot-1.png', data_url: DATA_URL }],
            created_at: '2026-12-25T08:00:00.000Z',
            turn_id: 't1',
          },
          {
            message_id: 'a1',
            role: 'agent',
            text: '已经收紧到 4px 并完成回归测试。',
            created_at: '2026-12-25T08:01:00.000Z',
            turn_id: 't1',
          },
          {
            message_id: 'u2',
            role: 'user',
            text: '[注释 1]\n> 仅注释无正文\n评论：确认这一段',
            created_at: '2026-12-25T08:02:00.000Z',
            turn_id: 't2',
          },
        ],
      });
    }
    return Response.json({ ok: true, sessions: [], available: false });
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(OriginalConversations, {
      original: { goalId: 'goal-1', agentId: 'builder', instance: 'inst-1', sessionId: 'loop-s1', updatedAt: null },
      goalId: 'goal-1',
      agents: ['builder'],
      token: 'tok',
      directReader: true,
      onAskGoalSteward: (text) => askedSteward.push(text),
    }));
    await new Promise((r) => setTimeout(r, 30));
  });

  try {
    // 1) History user message must NOT expose raw [注释 1] protocol text inside bubble.
    const bubbles = ui.root.findAllByProps({ className: 'bubble' });
    assert.equal(bubbles.length, 1, 'note-only user message u2 must not render an empty bubble');
    assert.equal(textOf(bubbles[0]!), '帮我调整好');
    assert.ok(!textOf(bubbles[0]!).includes('[注释 1]'));

    // 2) SentNotes chips rendered and expandable with attached image thumbnail.
    const chips = ui.root.findAllByProps({ className: 'notes-chip' });
    assert.equal(chips.length, 2);
    assert.ok(textOf(chips[0]!).includes(t('composer.noteAttached', 1)) || textOf(chips[1]!).includes(t('composer.noteAttached', 1)));

    const chipWithImg = chips.find((c) => textOf(c).includes(t('composer.noteAttached', 1)))!;
    await act(async () => { chipWithImg.props.onClick(); });
    const sentNotes = ui.root.findAllByType(SentNotes);
    assert.equal(sentNotes.length, 2);
    const attachedChip = ui.root.findByProps({ className: 'note-attached-chip with-thumbs' });
    assert.equal(attachedChip.findByType('img').props.src, DATA_URL);
    assert.equal(attachedChip.props.disabled, false);

    // 3) Assistant reply action bar carries Copy, Quote, Ask Goal Steward, More, Timestamp; NO Fork / Paperclip.
    const actionRow = ui.root.findByProps({ className: 'row message-actions original-message-actions' });
    assert.equal(actionRow.findAllByType(IconCopy).length, 1);
    assert.equal(actionRow.findAllByType(IconQuote).length, 1);
    assert.equal(actionRow.findAllByType(IconSparkle).length, 1);
    assert.equal(actionRow.findAllByType(IconFork).length, 0, 'Loop replies must never render a fake Fork button');
    assert.equal(actionRow.findAllByType(IconPaperclip).length, 0, 'Loop replies must never render a fake daemon reference button');
    assert.equal(actionRow.findAllByType('time').length, 1);

    const more = actionRow.findByType(MessageMore);
    assert.deepEqual(
      Array.from(more.props.actions, (a: { key: string }) => a.key),
      ['copy', 'copyQuote', 'quote', 'goal-steward', 'select'],
    );

    // 4) Clicking Ask Goal Steward invokes callback with full reply text.
    const stewardBtn = actionRow.find((n) => n.type === 'button' && n.props['aria-label'] === t('loopx.goalSteward.withMessage'));
    await act(async () => { stewardBtn.props.onClick(); });
    assert.deepEqual(askedSteward, ['已经收紧到 4px 并完成回归测试。']);

    // 5) Clicking Quote adds the reply as a note strip in OriginalConversationComposer.
    const quoteBtn = actionRow.find((n) => n.type === 'button' && n.props['aria-label'] === t('references.quote'));
    await act(async () => { quoteBtn.props.onClick(); });
    const composerNotes = ui.root.findByProps({ className: 'notes' });
    assert.equal(composerNotes.findAllByProps({ className: 'note-strip' }).length, 1);
    assert.ok(textOf(composerNotes).includes('已经收紧到 4px 并完成回归测试。'));

    // 6) Reader declares data-note-images="true" when session supports images.
    const reader = ui.root.findByProps({ className: 'goal-files-reader' });
    assert.equal(reader.props['data-note-images'], 'true');
  } finally {
    await act(async () => ui.unmount());
  }
});

test('OriginalConversationComposer syncs note images bidirectionally, resolves 附图：图片 N on send, and blocks pendingImages when imagesEnabled=false', async (ctx) => {
  const { revoked } = stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const posts: Array<Record<string, unknown>> = [];
  ctx.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST' && url.includes('/native-turn')) {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posts.push(body);
      return Response.json({
        ok: true,
        session_id: 'loop-s1',
        turn_id: 't-new',
        status: 'running',
        client_turn_id: 'managed.input.' + body.operation_id,
        events_url: '/api/chat/sessions/loop-s1/turns/t-new/events',
      });
    }
    if (url.includes('/chat/sessions?')) return directoryResp('loop-s1', true);
    if (url.includes('/chat/sessions/loop-s1')) {
      return Response.json({
        ok: true,
        schema_version: 'loopx_chat_store_v1',
        session: sessionMeta('loop-s1', true),
        messages: [],
      });
    }
    return Response.json({ ok: true, messages: [] });
  });

  // Case A: imagesEnabled=false rejects pendingImages honestly and revokes blob URLs.
  let disabledUi!: ReactTestRenderer;
  await act(async () => {
    disabledUi = create(createElement(OriginalConversationComposer, {
      target,
      token: 'tok',
      imagesEnabled: false,
      onHistory: () => {},
      note: { id: 'n-dis', quote: '引用', comment: '带图尝试', nonce: 1, pendingImages: [makePrepared('dis-img')] },
    }));
  });
  assert.ok(revoked.includes('blob:mock/dis-img'));
  assert.ok(disabledUi.root.findAllByProps({ role: 'alert' }).length >= 1 || disabledUi.root.findAllByProps({ className: 'note-attached-chip with-thumbs' }).length === 0);
  assert.equal(disabledUi.root.findAllByProps({ className: 'note-attached-chip with-thumbs' }).length, 0);
  await act(async () => disabledUi.unmount());

  // Case B: imagesEnabled=true binds images, supports bidirectional removal, and sends resolved indices.
  let ui!: ReactTestRenderer;
  const render = async (note: Parameters<typeof OriginalConversationComposer>[0]['note']) => act(async () => {
    const el = createElement(OriginalConversationComposer, {
      target,
      token: 'tok',
      imagesEnabled: true,
      onHistory: () => {},
      onTurnStarted: () => {},
      note,
    });
    if (ui) ui.update(el);
    else ui = create(el);
  });

  await render({ id: 'n1', quote: '第一处', comment: '看图一', nonce: 10, pendingImages: [makePrepared('img-a'), makePrepared('img-b')] });
  await render({ id: 'n2', quote: '第二处', comment: '看图三', nonce: 11, pendingImages: [makePrepared('img-c')] });

  // Draft shows 3 attachments and 2 note strips with bound image badges.
  assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 3);
  assert.equal(ui.root.findAllByProps({ className: 'note-attached-chip with-thumbs' }).length, 2);

  // Removing image 1 (img-a) from bottom attachment strip updates note 1 binding from 2 images to 1 image.
  const firstAttachRemove = ui.root.findAllByProps({ className: 'attachment-remove' })[0]!;
  await act(async () => { firstAttachRemove.props.onClick(); });
  assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 2);
  assert.ok(textOf(ui.root.findAllByProps({ className: 'note-attached-chip with-thumbs' })[0]!).includes(t('composer.noteAttached', 1)));

  // Send message: outgoing text uses re-indexed 1-based [图片 1] and [图片 2] matching the 2 remaining images.
  await act(async () => { ui.root.findByType('textarea').props.onChange({ target: { value: '请核对' } }); });
  await act(async () => { await ui.root.findByType('form').props.onSubmit({ preventDefault() {} }); });
  assert.equal(posts.length, 1);
  assert.equal(
    posts[0]!.message,
    '[注释 1]\n附图：图片 1\n> 第一处\n评论：看图一\n\n[注释 2]\n附图：图片 2\n> 第二处\n评论：看图三\n\n请核对',
  );
  assert.equal((posts[0]!.attachments as unknown[]).length, 2);

  // Adding a note with an image and removing that note removes the exclusively bound image too.
  await render({ id: 'n3', quote: '临时引用', comment: '', nonce: 12, pendingImages: [makePrepared('img-temp')] });
  assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 1);
  await act(async () => { ui.root.findByProps({ className: 'quote-remove' }).props.onClick(); });
  assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 0);

  await act(async () => ui.unmount());
});

test('OriginalConversations sets data-note-images="false" when session does not accept images', async (ctx) => {
  stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  ctx.mock.method(globalThis, 'fetch', async (input: unknown) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/chat/sessions')) return directoryResp('loop-s-noimg', false);
    return Response.json({
      ok: true,
      schema_version: 'loopx_chat_store_v1',
      session: sessionMeta('loop-s-noimg', false),
      messages: [],
    });
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(OriginalConversations, {
      original: { goalId: 'goal-1', agentId: 'builder', instance: 'inst-1', sessionId: 'loop-s-noimg', updatedAt: null },
      goalId: 'goal-1',
      agents: ['builder'],
      token: 'tok',
      directReader: true,
    }));
    await new Promise((r) => setTimeout(r, 30));
  });
  try {
    assert.equal(ui.root.findByProps({ className: 'goal-files-reader' }).props['data-note-images'], 'false');
  } finally {
    await act(async () => ui.unmount());
  }
});

test('P2-1: SentNotes chip count ignores out-of-range attachedImages indices', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(SentNotes, {
      notes: [{ quote: 'q', comment: 'c', attachedImages: [1, 5] }],
      images: [{ name: 'only.png', url: DATA_URL }],
      onOpenImage: () => {},
    }));
  });
  try {
    const chip = ui.root.findByProps({ className: 'notes-chip' });
    assert.ok(textOf(chip).includes(t('composer.noteAttached', 1)), 'chip must count only valid index 1');
    assert.ok(!textOf(chip).includes(t('composer.noteAttached', 2)), 'chip must not count out-of-range index 5');
  } finally {
    await act(async () => ui.unmount());
  }
});

test('P2-3 & P2-5: replacing same note id cleans old exclusive image, and quote-remove prevents blur on mouseDown', async (ctx) => {
  stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  let ui!: ReactTestRenderer;
  const render = async (note: Parameters<typeof OriginalConversationComposer>[0]['note']) => act(async () => {
    const el = createElement(OriginalConversationComposer, {
      target, token: 'tok', imagesEnabled: true, onHistory: () => {}, note,
    });
    if (ui) ui.update(el);
    else ui = create(el);
  });
  try {
    await render({ id: 'same-id', quote: '旧引用', comment: '旧评论', nonce: 1, pendingImages: [makePrepared('old-only')] });
    assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 1);

    // Replace same note id with a new nonce carrying a new image: old-only must be evicted!
    await render({ id: 'same-id', quote: '新引用', comment: '新评论', nonce: 2, pendingImages: [makePrepared('new-only')] });
    const attachments = ui.root.findAllByProps({ className: 'attachment' });
    assert.equal(attachments.length, 1, 'old exclusively bound image must be removed when same note id is replaced');
    assert.equal(attachments[0]!.findByType('img').props.alt, 'new-only.png');

    // quote-remove must prevent default on mouseDown so inline edit does not fire spurious onBlur first.
    let prevented = false;
    ui.root.findByProps({ className: 'quote-remove' }).props.onMouseDown({ preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true);
  } finally {
    await act(async () => ui.unmount());
  }
});

test('P1-3: concurrent image decodes in OriginalConversationComposer never exceed MAX_ORIGINAL_IMAGES (20)', async (ctx) => {
  stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const pngBytes = Buffer.from(IMG_PNG_BASE64, 'base64');
  const makeFile = (name: string) => new File([pngBytes], name, { type: 'image/png' });

  // Stub Image / FileReader / URL.createObjectURL so prepareImage runs asynchronously in Node.
  const prevImage = (globalThis as Record<string, unknown>).Image;
  const prevFileReader = (globalThis as Record<string, unknown>).FileReader;
  const prevCreateUrl = URL.createObjectURL;
  URL.createObjectURL = () => 'blob:mock/generated';
  (globalThis as Record<string, unknown>).Image = class {
    naturalWidth = 10;
    naturalHeight = 10;
    width = 10;
    height = 10;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    set src(_v: string) { setTimeout(() => this.onload?.(), 10); }
  };
  (globalThis as Record<string, unknown>).FileReader = class {
    result: string | null = DATA_URL;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    readAsDataURL() { setTimeout(() => this.onload?.(), 5); }
  };
  ctx.after(() => {
    URL.createObjectURL = prevCreateUrl;
    if (prevImage !== undefined) (globalThis as Record<string, unknown>).Image = prevImage;
    else delete (globalThis as Record<string, unknown>).Image;
    if (prevFileReader !== undefined) (globalThis as Record<string, unknown>).FileReader = prevFileReader;
    else delete (globalThis as Record<string, unknown>).FileReader;
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(OriginalConversationComposer, {
      target, token: 'tok', imagesEnabled: true, onHistory: () => {},
    }));
  });
  try {
    const fileInput = ui.root.findByProps({ type: 'file' });
    // Fire two overlapping picks of 12 files each (24 total): cap must strictly hold at 20!
    const batchA = Array.from({ length: 12 }, (_, i) => makeFile(`a-${i}.png`));
    const batchB = Array.from({ length: 12 }, (_, i) => makeFile(`b-${i}.png`));
    await act(async () => {
      fileInput.props.onChange({ target: { files: batchA }, value: 'x' });
      fileInput.props.onChange({ target: { files: batchB }, value: 'y' });
      await new Promise((r) => setTimeout(r, 80));
    });
    assert.equal(ui.root.findAllByProps({ className: 'attachment' }).length, 20, 'concurrent picks must never exceed 20 images');
  } finally {
    await act(async () => ui.unmount());
  }
});

test('P1-4: context menu ignores native_loopx system turns, error rows, waitReason rows, and linked handoff prep messages', async (ctx) => {
  stubBrowserStorage(ctx);
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const prevMatchMedia = globalThis.matchMedia;
  const prevElement = (globalThis as Record<string, unknown>).Element;
  const prevWindow = (globalThis as Record<string, unknown>).window;
  class FakeElement {
    dataset: Record<string, string>;
    constructor(id: string) { this.dataset = { messageKey: id }; }
    closest(sel: string) { return sel === '[data-message-key]' ? this : null; }
  }
  (globalThis as Record<string, unknown>).Element = FakeElement;
  (globalThis as Record<string, unknown>).window = { getSelection: () => null };
  Object.defineProperty(globalThis, 'matchMedia', {
    configurable: true,
    value: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  ctx.after(() => {
    if (prevMatchMedia) globalThis.matchMedia = prevMatchMedia;
    if (prevElement !== undefined) (globalThis as Record<string, unknown>).Element = prevElement;
    else delete (globalThis as Record<string, unknown>).Element;
    if (prevWindow !== undefined) (globalThis as Record<string, unknown>).window = prevWindow;
    else delete (globalThis as Record<string, unknown>).window;
  });

  ctx.mock.method(globalThis, 'fetch', async (input: unknown) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/chat/sessions')) return directoryResp('loop-s-ctx', false);
    return Response.json({
      ok: true,
      schema_version: 'loopx_chat_store_v1',
      session: sessionMeta('loop-s-ctx', false),
      messages: [
        { message_id: 'sys-1', role: 'user', origin: 'native_loopx', text: 'System wake text', turn_id: 'ts', created_at: '2026-12-25T08:00:00Z' },
        { message_id: 'err-1', role: 'error', text: 'Private error trace', turn_id: 'te', created_at: '2026-12-25T08:01:00Z' },
        { message_id: 'managed.tw.completed', role: 'agent', text: 'Paused internal', wait_reason: 'wait', turn_id: 'tw', created_at: '2026-12-25T08:02:00Z' },
      ],
    });
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(OriginalConversations, {
      original: { goalId: 'goal-1', agentId: 'builder', instance: 'inst-1', sessionId: 'loop-s-ctx', updatedAt: null },
      goalId: 'goal-1',
      agents: ['builder'],
      token: 'tok',
      directReader: true,
    }));
    await new Promise((r) => setTimeout(r, 30));
  });
  try {
    const list = ui.root.findByProps({ className: 'original-messages' });
    for (const id of ['sys-1', 'err-1', 'managed.tw.completed']) {
      let prevented = false;
      const fakeTarget = new FakeElement(id);
      await act(async () => {
        list.props.onContextMenu({
          nativeEvent: { pointerType: 'mouse' },
          target: fakeTarget,
          clientX: 100,
          clientY: 100,
          preventDefault: () => { prevented = true; },
        });
      });
      assert.equal(prevented, true);
      // PointMessageMenu must NOT be mounted for excluded message types.
      assert.equal(ui.root.findAllByProps({ className: 'message-menu-anchor' }).length, 0, `context menu must not open for ${id}`);
    }
  } finally {
    await act(async () => ui.unmount());
  }
});

test('P1-5: App.tsx and GoalDetails.tsx guard onAskGoalSteward strictly against linkView, readOnlySession, and stopped Goals', async () => {
  const { readFileSync } = await import('node:fs');
  const appSrc = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  const detailsSrc = readFileSync(new URL('../src/components/GoalDetails.tsx', import.meta.url), 'utf8');
  const matches = appSrc.match(/onAskGoalSteward=\{!readOnlySession && !linkView && goalReaderAvailable \?/g) ?? [];
  assert.equal(matches.length, 2, 'both LaunchedConversation and ManagedConversation must guard onAskGoalSteward against linkView and unavailable goalReader');
  assert.ok(appSrc.includes('onAskSteward={readOnlySession || linkView || !goalReaderAvailable ? undefined'));
  const detailMatches = detailsSrc.match(/onAskGoalSteward=\{!readOnlySession && !goalStopped && onAskSteward \?/g) ?? [];
  assert.equal(detailMatches.length, 2, 'both OriginalConversations mounts in GoalDetails must guard onAskGoalSteward with !goalStopped');
});
