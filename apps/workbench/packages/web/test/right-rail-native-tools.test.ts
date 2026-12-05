import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement, type MouseEvent } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { t } from '../src/i18n';
import {
  IconDesktop,
  IconFiles,
  IconMore,
  IconOverview,
  IconTerminal,
  IconTrace,
  IconWorktree,
} from '../src/components/icons';
import { LoopRightRail, type LoopRightRailProps } from '../src/components/LoopRightRail';

(globalThis as unknown as { React: typeof React }).React = React;

/** Every handler the rail knows, so a render with all of them shows every button. */
const allHandlers = (): Required<Pick<LoopRightRailProps,
  | 'onToggleOverview' | 'onOpenFiles' | 'onOpenGit' | 'onOpenTerminal'
  | 'onOpenTrace' | 'onToggleDesktop' | 'onOpenMore'>> => ({
  onToggleOverview: () => undefined,
  onOpenFiles: () => undefined,
  onOpenGit: () => undefined,
  onOpenTerminal: () => undefined,
  onOpenTrace: () => undefined,
  onToggleDesktop: () => undefined,
  onOpenMore: () => undefined,
});

/** The `data-testid` of every rail button, in the order the markup shows them. */
const buttonOrder = (html: string) =>
  [...html.matchAll(/data-testid="(rail-btn-[a-z]+)"/g)].map((m) => m[1]);

/** The markup of one rail button, isolated by its test id. */
const buttonHtml = (html: string, id: string) => {
  const start = html.indexOf(`data-testid="${id}"`);
  assert.notEqual(start, -1, `${id} must render`);
  const open = html.lastIndexOf('<button', start);
  const close = html.indexOf('</button>', start);
  return html.slice(open, close + '</button>'.length);
};

const svgOf = (icon: React.ReactElement) => renderToStaticMarkup(icon);

test('LoopRightRail renders the seven original tool icons in order inside the rail, with no drawer of its own', () => {
  const html = renderToStaticMarkup(createElement(LoopRightRail, allHandlers()));

  assert.match(html, /<nav class="wb-right-rail" data-testid="wb-right-rail" aria-label="[^"]+">/);
  assert.deepEqual(buttonOrder(html), [
    'rail-btn-overview',
    'rail-btn-files',
    'rail-btn-git',
    'rail-btn-terminal',
    'rail-btn-trace',
    'rail-btn-desktop',
    'rail-btn-more',
  ]);
  // One quiet rule between the overview and the workbench tools beneath it.
  assert.equal((html.match(/<span class="wb-rail-sep" aria-hidden="true"><\/span>/g) ?? []).length, 1);
  assert.ok(
    html.indexOf('rail-btn-overview') < html.indexOf('wb-rail-sep')
      && html.indexOf('wb-rail-sep') < html.indexOf('rail-btn-files'),
    'the separator sits between the overview button and the tools',
  );

  // Each button carries the original icon at 16px and the workbench's own wording for it.
  const expected: Array<[string, string, string, React.ReactElement]> = [
    ['rail-btn-overview', t('overview.label'), t('overview.label'), createElement(IconOverview, { size: 16 })],
    ['rail-btn-files', t('files.files'), t('files.files'), createElement(IconFiles, { size: 16 })],
    ['rail-btn-git', t('git.label'), t('git.label'), createElement(IconWorktree, { size: 16 })],
    ['rail-btn-terminal', t('actions.terminal'), t('actions.terminal'), createElement(IconTerminal, { size: 16 })],
    ['rail-btn-trace', t('trace.openTrace'), t('trace.openTrace'), createElement(IconTrace, { size: 16 })],
    ['rail-btn-desktop', t('desktop.title'), t('desktop.title'), createElement(IconDesktop, { size: 16 })],
    ['rail-btn-more', t('app.threadMore'), t('app.threadMore'), createElement(IconMore, { size: 16 })],
  ];
  for (const [id, label, title, icon] of expected) {
    const button = buttonHtml(html, id);
    assert.ok(button.includes(`aria-label="${label}"`), `${id} aria-label`);
    assert.ok(button.includes(`title="${title}"`), `${id} title`);
    assert.ok(button.includes(svgOf(icon)), `${id} shows its original 16px icon`);
    assert.equal((button.match(/<svg /g) ?? []).length, 1, `${id} shows exactly one icon`);
    assert.match(button, /<svg width="16" height="16" /, `${id} icon is 16px, not the old 15px or the default 18px`);
  }

  // Nothing is open, so nothing reads as pressed, and no panel is fabricated by the rail.
  assert.equal((html.match(/aria-pressed="false"/g) ?? []).length, 6, 'six toggles rest unpressed');
  assert.doesNotMatch(html, /aria-pressed="true"/);
  assert.doesNotMatch(html, / active/);
  assert.doesNotMatch(html, / attention/);
  assert.doesNotMatch(html, /wb-rail-dot/);
  assert.doesNotMatch(html, /aria-busy="true"/);
  assert.doesNotMatch(html, /wb-right-drawer/);
  assert.doesNotMatch(html, /wb-drawer-scrim/);
  assert.doesNotMatch(html, /rail-btn-subtasks|rail-btn-schedules|rail-btn-supervision|wb-rail-close/);
});

test('LoopRightRail reflects the open state of each workbench panel on its own button', () => {
  const html = renderToStaticMarkup(
    createElement(LoopRightRail, {
      ...allHandlers(),
      overviewOpen: true,
      filesOpen: true,
      gitOpen: true,
      terminalOpen: true,
      traceOpen: true,
      desktopOpen: true,
      overviewBusy: true,
    }),
  );

  for (const id of ['rail-btn-overview', 'rail-btn-files', 'rail-btn-git', 'rail-btn-terminal', 'rail-btn-trace', 'rail-btn-desktop']) {
    const button = buttonHtml(html, id);
    assert.match(button, /class="wb-rail-btn active"/, `${id} is active while its panel is open`);
    assert.ok(button.includes('aria-pressed="true"'), `${id} is pressed while its panel is open`);
  }
  assert.ok(buttonHtml(html, 'rail-btn-overview').includes('aria-busy="true"'));
  // The more menu is a menu, not a panel: it never reads as pressed.
  assert.match(buttonHtml(html, 'rail-btn-more'), /class="wb-rail-btn"/);
  assert.doesNotMatch(buttonHtml(html, 'rail-btn-more'), /aria-pressed/);
  // Even with the overview open, the panel is the workbench's: the rail draws no drawer or scrim.
  assert.doesNotMatch(html, /wb-right-drawer|wb-drawer-scrim/);
  assert.equal((html.match(/<nav /g) ?? []).length, 1);
});

test('LoopRightRail shows the needs-you dot, attention class and count only while items wait on the owner', () => {
  const waiting = renderToStaticMarkup(
    createElement(LoopRightRail, { ...allHandlers(), overviewNeeds: 3 }),
  );
  const waitingButton = buttonHtml(waiting, 'rail-btn-overview');
  assert.match(waitingButton, /class="wb-rail-btn attention"/);
  assert.ok(waitingButton.includes(`title="${t('overview.needsYou', 3)}"`));
  assert.ok(waitingButton.includes(`aria-label="${t('overview.label')}"`), 'the accessible name stays the overview');
  assert.equal((waitingButton.match(/<span class="wb-rail-dot" aria-hidden="true"><\/span>/g) ?? []).length, 1);
  assert.ok(waitingButton.indexOf('</svg>') < waitingButton.indexOf('wb-rail-dot'), 'the dot follows the icon');
  assert.doesNotMatch(waiting, / active/);

  const openAndWaiting = renderToStaticMarkup(
    createElement(LoopRightRail, { ...allHandlers(), overviewOpen: true, overviewNeeds: 1 }),
  );
  assert.match(buttonHtml(openAndWaiting, 'rail-btn-overview'), /class="wb-rail-btn active attention"/);
  assert.ok(buttonHtml(openAndWaiting, 'rail-btn-overview').includes(`title="${t('overview.needsYou', 1)}"`));

  for (const overviewNeeds of [0, undefined]) {
    const settled = renderToStaticMarkup(createElement(LoopRightRail, { ...allHandlers(), overviewNeeds }));
    const settledButton = buttonHtml(settled, 'rail-btn-overview');
    assert.match(settledButton, /class="wb-rail-btn"/);
    assert.ok(settledButton.includes(`title="${t('overview.label')}"`));
    assert.doesNotMatch(settledButton, /wb-rail-dot/);
  }
});

test('LoopRightRail only draws the buttons whose handler was handed in', () => {
  const overviewOnly = renderToStaticMarkup(createElement(LoopRightRail, { onToggleOverview: () => undefined }));
  assert.deepEqual(buttonOrder(overviewOnly), ['rail-btn-overview']);
  assert.doesNotMatch(overviewOnly, /wb-rail-sep/, 'no separator without tools below the overview');

  const toolsOnly = renderToStaticMarkup(
    createElement(LoopRightRail, { onOpenFiles: () => undefined, onOpenMore: () => undefined }),
  );
  assert.deepEqual(buttonOrder(toolsOnly), ['rail-btn-files', 'rail-btn-more']);
  assert.doesNotMatch(toolsOnly, /wb-rail-sep/, 'no separator without an overview above the tools');

  const empty = renderToStaticMarkup(createElement(LoopRightRail, {}));
  assert.match(empty, /<nav class="wb-right-rail" data-testid="wb-right-rail" aria-label="[^"]+"><\/nav>/);
});

test('LoopRightRail reports each press to its handler and anchors the more menu just under the button', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });
  const calls: string[] = [];
  let moreAnchor: { x: number; y: number } | undefined;
  let renderer!: ReactTestRenderer;

  await act(async () => {
    renderer = create(
      createElement(LoopRightRail, {
        onToggleOverview: () => calls.push('overview'),
        onOpenFiles: () => calls.push('files'),
        onOpenGit: () => calls.push('git'),
        onOpenTerminal: () => calls.push('terminal'),
        onOpenTrace: () => calls.push('trace'),
        onToggleDesktop: () => calls.push('desktop'),
        onOpenMore: (x, y) => {
          calls.push('more');
          moreAnchor = { x, y };
        },
      }),
    );
  });

  const press = async (id: string, event?: unknown) => {
    await act(async () => {
      renderer.root.findByProps({ 'data-testid': id }).props.onClick(event);
    });
  };

  for (const id of ['rail-btn-overview', 'rail-btn-files', 'rail-btn-git', 'rail-btn-terminal', 'rail-btn-trace', 'rail-btn-desktop']) {
    await press(id);
  }
  assert.deepEqual(calls, ['overview', 'files', 'git', 'terminal', 'trace', 'desktop']);

  // The more menu is anchored at the button's bottom-left corner, 6px below its bottom edge.
  const rect = { left: 1404, top: 300, bottom: 328, right: 1432, width: 28, height: 28, x: 1404, y: 300, toJSON: () => ({}) };
  const moreEvent = { currentTarget: { getBoundingClientRect: () => rect } } as unknown as MouseEvent<HTMLButtonElement>;
  await press('rail-btn-more', moreEvent);
  assert.deepEqual(calls, ['overview', 'files', 'git', 'terminal', 'trace', 'desktop', 'more']);
  assert.deepEqual(moreAnchor, { x: 1404, y: 334 });

  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-right-rail' }).length, 1);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-right-drawer' }).length, 0);
  assert.equal(renderer.root.findAllByProps({ 'data-testid': 'wb-drawer-scrim' }).length, 0);
});
