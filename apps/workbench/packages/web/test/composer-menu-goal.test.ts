import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { readFileSync } from 'node:fs';
import { ComposerMenu, type GoalCapability } from '../src/components/ComposerMenu.js';
import { t } from '../src/i18n/index.js';

// In the Node test environment the i18n source language is zh, so these are the exact labels the
// buggy native agent /goal capability leaked into the LoopX '+' menu.
const GOAL_ACTIONS = ['set', 'show', 'clear'] as const;
const GOAL_LABELS = GOAL_ACTIONS.map(action => t(`goal.${action}` as const));
assert.deepEqual(GOAL_LABELS, ['设置目标', '查看目标', '清除目标']);

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

function nativeGoal(): GoalCapability {
  return { controls: ['show', 'pause', 'clear'], actions: ['set', 'show', 'clear'] };
}

type MenuProps = Parameters<typeof ComposerMenu>[0];

async function renderMenu(props: Partial<MenuProps> = {}): Promise<ReactTestRenderer> {
  let renderer!: ReactTestRenderer;
  await act(async () => {
    renderer = create(createElement(ComposerMenu, {
      commands: [],
      running: false,
      attachTitle: 'Upload',
      onAttach: () => undefined,
      onBrowse: () => undefined,
      onGoal: () => undefined,
      close: () => undefined,
      ...props,
    }));
  });
  return renderer;
}

function menuRoot(renderer: ReactTestRenderer): ReactTestInstance {
  return renderer.root.findByProps({ 'data-testid': 'composer-plus-menu' });
}

function nodeText(node: ReactTestInstance): string {
  const children = node.children;
  if (Array.isArray(children)) return children.map(child => (typeof child === 'string' ? child : '')).join('');
  return children == null ? '' : String(children);
}

function labelTexts(renderer: ReactTestRenderer): string[] {
  return renderer.root.findAllByProps({ className: 'pop-item-label' }).map(nodeText);
}

function isDivider(node: ReactTestInstance): boolean {
  return node.props?.className === 'pop-divider';
}

/** A divider is orphaned when it is the last child or is immediately followed by another divider. */
function orphanDividerCount(renderer: ReactTestRenderer): number {
  const children = menuRoot(renderer).children.filter(
    (child): child is ReactTestInstance => typeof child === 'object' && child !== null,
  );
  let orphans = 0;
  for (let i = 0; i < children.length; i += 1) {
    if (!isDivider(children[i])) continue;
    const next = children[i + 1];
    if (next === undefined || isDivider(next)) orphans += 1;
  }
  return orphans;
}

function findItemButton(renderer: ReactTestRenderer, label: string): ReactTestInstance | undefined {
  return renderer.root.findAllByType('button').find((button) => {
    const labels = button.findAllByProps({ className: 'pop-item-label' });
    return labels.some(node => nodeText(node) === label);
  });
}

test('ComposerMenu hides every native goal item and leaves no orphan divider when goal is undefined (new loop / LoopX)', async () => {
  const renderer = await renderMenu({ goal: undefined });
  const labels = labelTexts(renderer);
  for (const label of GOAL_LABELS) {
    assert.equal(labels.includes(label), false, `goal item ${label} must not render without a goal capability`);
    assert.equal(findItemButton(renderer, label), undefined, `no button for ${label}`);
  }
  assert.equal(orphanDividerCount(renderer), 0, 'the menu must not contain a divider without a following item');
  // The generic Actions/Skills tail still renders, anchored by the trailing divider.
  assert.ok(labels.includes(t('composerMenu.actions')), 'Actions entry remains');
  assert.ok(labels.includes(t('composerMenu.skills')), 'Skills entry remains');
  renderer.unmount();
});

test('ComposerMenu stays clean for the real < 新 loop> shape (writing mode present, goal suppressed)', async () => {
  const renderer = await renderMenu({
    goal: undefined,
    writingMode: { active: false, disabled: false, onChange: () => undefined },
    onReference: () => undefined,
  });
  const labels = labelTexts(renderer);
  for (const label of GOAL_LABELS) {
    assert.equal(labels.includes(label), false, `goal item ${label} must not render for a new loop`);
  }
  assert.equal(orphanDividerCount(renderer), 0, 'writing/reference dividers must each be followed by their item');
  assert.ok(labels.includes(t('writing.mode')), 'writing mode remains available for the hub-owned writing surface');
  renderer.unmount();
});

test('ComposerMenu renders set/show/clear goal items for an ordinary non-LoopX thread with a goal capability', async () => {
  const onGoal: string[] = [];
  const closed: string[] = [];
  const renderer = await renderMenu({
    goal: nativeGoal(),
    onGoal: (action) => onGoal.push(action),
    close: () => closed.push('close'),
  });
  const labels = labelTexts(renderer);
  for (const label of GOAL_LABELS) {
    assert.ok(labels.includes(label), `expected native goal item ${label} for a non-LoopX thread`);
  }
  assert.equal(orphanDividerCount(renderer), 0, 'goal divider is anchored by the goal items');

  // Clicking each native goal action routes through onGoal with the action and closes the menu.
  for (const action of GOAL_ACTIONS) {
    const button = findItemButton(renderer, t(`goal.${action}` as const));
    assert.ok(button, `goal button for ${action} exists`);
    await act(async () => {
      button!.props.onClick();
    });
    assert.deepEqual(onGoal, GOAL_ACTIONS.slice(0, GOAL_ACTIONS.indexOf(action) + 1));
  }
  assert.equal(closed.length, 3, 'each goal pick closes the menu');
  renderer.unmount();
});

test('App wiring suppresses native goal props for controller turns, every LoopX composer while keeping /goal hidden', () => {
  const app = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
  assert.match(
    app,
    /goal=\{controller\.turn \|\| loopComposer \? undefined : activeCaps\?\.goal\}/,
    'the + menu goal capability is suppressed for LoopX composers, controller turns and drafts',
  );
  assert.match(
    app,
    /goalState=\{controller\.turn \|\| loopComposer \? undefined : goalView\}/,
    'the live goal card state is suppressed alongside the capability on LoopX composers',
  );
  assert.doesNotMatch(
    app,
    /goal=\{controller\.turn \? undefined : activeCaps\?\.goal\}/,
    'the old controller-only suppression must not return',
  );
  // hiddenCommands must still carry 'goal' whenever the agent advertises it, so the slash command
  // cannot leak back into the command palette / slash menu on LoopX surfaces.
  assert.match(
    app,
    /\.\.\.\(activeCaps\?\.goal \? \['goal'\] : \[\]\)/,
    "hiddenCommands still hides the agent's raw /goal slash command",
  );
});

test('the empty composer menu without a native goal has no goal buttons or orphan divider', async () => {
  const renderer = await renderMenu({ goal: undefined, running: true });
  const labels = labelTexts(renderer);
  for (const action of ['set', 'show', 'pause', 'resume', 'clear'] as const) {
    const label = t(`goal.${action}` as const);
    assert.equal(labels.includes(label), false, `bound-canvas + menu must not contain native ${label}`);
    assert.equal(findItemButton(renderer, label), undefined, `no native goal button for ${label}`);
  }
  assert.equal(orphanDividerCount(renderer), 0, 'no orphaned divider after removing all native goal items');
  renderer.unmount();
});
