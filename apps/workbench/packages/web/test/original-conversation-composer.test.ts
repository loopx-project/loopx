import assert from 'node:assert/strict';
import test from 'node:test';
import { t } from '../src/i18n';
import { openPopoverTrigger } from './popover-test-utils';

const target = { sessionId: 's', goalId: 'goal', agentId: 'reader', instance: 'one', updatedAt: null };

async function renderComposer(ctx: import('node:test').TestContext) {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { OriginalConversationComposer } = await import('../src/components/OriginalConversationComposer');
  const store = new Map<string, string>();
  const localStore = new Map<string, string>();
  for (const [key, value] of Object.entries({
    React,
    sessionStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, text: string) => store.set(key, text),
      removeItem: (key: string) => store.delete(key),
    },
    localStorage: {
      getItem: (key: string) => localStore.get(key) ?? null,
      setItem: (key: string, text: string) => localStore.set(key, text),
      removeItem: (key: string) => localStore.delete(key),
    },
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    ctx.after(() => previous
      ? Object.defineProperty(globalThis, key, previous)
      : Reflect.deleteProperty(globalThis, key));
  }
  return { React, act, create, OriginalConversationComposer };
}

test('managed composer stays collapsed and queue-only until focus, draft, or the + menu opens', async ctx => {
  const { React, act, create, OriginalConversationComposer } = await renderComposer(ctx);
  let ui!: ReturnType<typeof create>;
  const activeTurn = { turnId: 'run-1', status: 'running', eventsPath: '/events', startedAt: null };
  await act(async () => {
    ui = create(React.createElement(OriginalConversationComposer, {
      target, activeTurn, imagesEnabled: true, steeringImages: true, onHistory: () => {},
      toolsMenu: React.createElement('div', { 'data-test': 'managed-tools' }, 'controls'),
    }));
  });
  ctx.after(() => act(() => ui.unmount()));

  const form = ui.root.findByType('form');
  assert.equal(form.props['data-original-composer-mode'], 'queue');
  const input = ui.root.findByType('textarea');
  assert.equal(input.props['data-original-composer-input'], 'true');
  assert.equal(input.props['aria-label'], t('loopx.original.message'));
  assert.equal(input.props.placeholder, t('loopx.original.queueCollapsedPlaceholder'));
  assert.equal(input.parent?.props.className, 'original-composer-pill collapsed');
  assert.equal(typeof input.parent?.props.onDrop, 'function');
  assert.equal(typeof input.parent?.props.onPaste, 'function');
  assert.equal(typeof input.props.onPaste, 'function');

  // All occasional options live behind the canonical anchored + Popover.
  const plus = ui.root.findByProps({ 'data-testid': 'original-plus-btn' });
  assert.equal(plus.props['aria-expanded'], false);
  assert.equal(ui.root.findAllByProps({ 'data-test': 'managed-tools' }).length, 0);
  assert.doesNotMatch(JSON.stringify(ui.toJSON()), /addImage/);

  // No visible swap, steer, or secondary queue button remains.
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-swap': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-steer': 'true' }).length, 0);
  assert.equal(ui.root.findAllByProps({ className: /original-composer-secondary/ }).length, 0);
  const submit = ui.root.findByProps({ 'data-original-composer-submit': 'true' });
  assert.equal(submit.props['aria-label'], t('loopx.original.queueNext'));
  assert.equal(submit.props['data-original-composer-queue'], 'true');
  assert.equal(submit.props.disabled, true, 'empty draft keeps the quiet disabled circle');

  // Pointer-focusing + must not expand first and move the button away from the click.
  await act(async () => { input.parent!.props.onFocus({ target: plus }); });
  assert.equal(ui.root.findByType('textarea').parent?.props.className, 'original-composer-pill collapsed');
  await openPopoverTrigger(ui, 'original-plus-btn');
  assert.equal(ui.root.findByType('textarea').parent?.props.className, 'original-composer-pill collapsed',
    'opening + must not move the capsule away from its anchor before pointer click completes');
  await act(async () => { ui.root.findByProps({ 'data-testid': 'original-plus-btn' }).props.onClick(); });

  // Focus expands the pill without adding a second action row.
  await act(async () => { input.parent!.props.onFocus(); });
  assert.equal(ui.root.findByType('textarea').parent?.props.className, 'original-composer-pill');

  // Opening + also expands and mounts the standard menu and managed slot.
  await openPopoverTrigger(ui, 'original-plus-btn');
  const panel = ui.root.findAllByProps({ role: 'menu' })
    .find(node => node.props['aria-label'] === t('loopx.original.composerTools'))!;
  assert.match(panel.props.className, /pop-panel anchored-pop/);
  assert.ok(panel.findAllByProps({ role: 'menuitem', className: 'pop-item' }).length >= 1);
  assert.ok(ui.root.findByProps({ 'data-test': 'managed-tools' }));
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.original.addImage')));
  assert.equal(ui.root.findByType('textarea').parent?.props.className, 'original-composer-pill');

  // Typing a draft enables the single circular queue/send action.
  await act(async () => {
    ui.root.findByType('textarea').props.onChange({ target: { value: '继续整理已确认的结论' } });
  });
  assert.equal(ui.root.findByProps({ 'data-original-composer-submit': 'true' }).props.disabled, false);
  assert.equal(ui.root.findAllByProps({ 'data-original-composer-swap': 'true' }).length, 0);
});
