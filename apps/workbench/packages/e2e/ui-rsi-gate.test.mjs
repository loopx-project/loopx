import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  RSI_MATRIX,
  findViewportViolations,
  findControlOverlaps,
  measureHorizontalJump,
  checkScrollableMenuLastItem,
  createRuntimeErrorCollector,
} from './ui-rsi-gate.mjs';

test('RSI_MATRIX covers 390x844 mobile and 1280x900 desktop across light and dark themes', () => {
  assert.equal(RSI_MATRIX.length, 4);
  const keys = RSI_MATRIX.map((entry) => `${entry.width}x${entry.height}:${entry.colorScheme}:${entry.mobile ? 'mobile' : 'desktop'}`);
  assert.deepEqual(keys, [
    '390x844:light:mobile',
    '390x844:dark:mobile',
    '1280x900:light:desktop',
    '1280x900:dark:desktop',
  ]);
});

test('findViewportViolations reports viewport, clipping-ancestor, hidden, missing, and non-finite controls', () => {
  const viewport = { width: 390, height: 844 };
  const okBoxes = [
    {
      label: 'textarea', left: 16, right: 374, top: 720, bottom: 780, width: 358, height: 60,
      clipBounds: [{ label: '.composer-box', clipX: true, clipY: true, left: 12, right: 378, top: 710, bottom: 830 }],
    },
    { label: 'send', left: 330, right: 390.5, top: 790, bottom: 844.5, width: 60.5, height: 54.5 },
    { label: 'hidden-optional', left: -50, right: -10, top: 0, bottom: 0, width: 0, height: 0 },
  ];
  assert.deepEqual(findViewportViolations(viewport, okBoxes, 1), []);

  const badBoxes = [
    { label: 'clipped-right', left: 360, right: 410, top: 790, bottom: 830, width: 50, height: 40 },
    { label: 'clipped-bottom', left: 20, right: 120, top: 820, bottom: 860, width: 100, height: 40 },
    { label: 'clipped-left', left: -5, right: 50, top: 20, bottom: 50, width: 55, height: 30 },
    { label: 'missing-required', required: true, missing: true },
    { label: 'nan-box', left: Number.NaN, right: 50, top: 20, bottom: 50, width: 50, height: 30 },
    // Inside 390px viewport, but clipped by an overflow:hidden ancestor whose right edge is 316px.
    {
      label: 'ancestor-clipped-btn', left: 290, right: 386, top: 790, bottom: 826, width: 96, height: 36,
      clipBounds: [{ label: '.composer-bar', clipX: true, clipY: false, left: 16, right: 316, top: 784, bottom: 832 }],
    },
    { label: 'visibility-hidden-btn', required: true, styleHidden: true, left: 20, right: 60, top: 790, bottom: 826, width: 40, height: 36 },
  ];
  const violations = findViewportViolations(viewport, badBoxes, 1);
  assert.equal(violations.length, 7);
  assert.match(violations[0], /clipped-right.*right/);
  assert.match(violations[1], /clipped-bottom.*bottom/);
  assert.match(violations[2], /clipped-left.*left/);
  assert.match(violations[3], /missing-required.*missing/);
  assert.match(violations[4], /nan-box.*non-finite/);
  assert.match(violations[5], /ancestor-clipped-btn.*clipped by ancestor \.composer-bar/);
  assert.match(violations[6], /visibility-hidden-btn.*hidden by computed style/);
});

test('findControlOverlaps detects colliding sibling controls while allowing adjacent controls', () => {
  const clean = [
    { label: 'plus', left: 16, right: 48, top: 790, bottom: 822, width: 32, height: 32 },
    { label: 'usage', left: 210, right: 260, top: 790, bottom: 822, width: 50, height: 32 },
    { label: 'model', left: 268, right: 340, top: 790, bottom: 822, width: 72, height: 32 },
  ];
  assert.deepEqual(findControlOverlaps(clean, 1), []);

  const overlapping = [
    { label: 'usage', left: 210, right: 280, top: 790, bottom: 822, width: 70, height: 32 },
    { label: 'model', left: 265, right: 340, top: 790, bottom: 822, width: 75, height: 32 },
  ];
  const issues = findControlOverlaps(overlapping, 1);
  assert.equal(issues.length, 1);
  assert.match(issues[0], /usage overlaps model/);
});

test('measureHorizontalJump enforces <= tolerancePx horizontal stability', () => {
  const steady = measureHorizontalJump({ x: 312.2 }, { x: 312.8 }, 1);
  assert.equal(steady.ok, true);
  assert.ok(steady.dx <= 1);

  const jumped = measureHorizontalJump({ x: 312 }, { x: 320 }, 1);
  assert.equal(jumped.ok, false);
  assert.equal(jumped.dx, 8);
});

test('checkScrollableMenuLastItem catches bottom, top, viewport, degenerate last item, hidden item, and text mismatch', () => {
  const menu = { left: 16, right: 374, top: 200, bottom: 520 };
  assert.equal(
    checkScrollableMenuLastItem(menu, { left: 20, right: 370, top: 480, bottom: 518 }, 844, 1, {
      expectedLastText: '/rsi-cmd-24',
      actualLastText: '/rsi-cmd-24',
      styleVisible: true,
      reachedBottom: true,
    }).ok,
    true,
  );

  const clippedByMenu = checkScrollableMenuLastItem(menu, { top: 500, bottom: 540 }, 844, 1);
  assert.equal(clippedByMenu.ok, false);
  assert.match(clippedByMenu.reason, /menu/);

  const clippedByViewport = checkScrollableMenuLastItem({ top: 600, bottom: 880 }, { top: 820, bottom: 860 }, 844, 1);
  assert.equal(clippedByViewport.ok, false);
  assert.match(clippedByViewport.reason, /viewport/);

  const clippedAboveViewport = checkScrollableMenuLastItem({ top: -40, bottom: 300 }, { top: -12, bottom: 24 }, 844, 1);
  assert.equal(clippedAboveViewport.ok, false);
  assert.match(clippedAboveViewport.reason, /viewport top/);

  const degenerateMenu = checkScrollableMenuLastItem({ top: 200, bottom: 200 }, { top: 200, bottom: 240 }, 844, 1);
  assert.equal(degenerateMenu.ok, false);
  assert.match(degenerateMenu.reason, /degenerate/);

  // Negative controls for mounted-but-hidden or zero-sized final item (must NEVER silently fall back to item 23).
  const degenerateLastItem = checkScrollableMenuLastItem(menu, { left: 0, right: 0, top: 0, bottom: 0 }, 844, 1);
  assert.equal(degenerateLastItem.ok, false);
  assert.match(degenerateLastItem.reason, /last menu item.*degenerate/);

  const hiddenLastItem = checkScrollableMenuLastItem(menu, { left: 20, right: 370, top: 480, bottom: 518 }, 844, 1, {
    styleVisible: false,
  });
  assert.equal(hiddenLastItem.ok, false);
  assert.match(hiddenLastItem.reason, /hidden by computed style/);

  const wrongLastItem = checkScrollableMenuLastItem(menu, { left: 20, right: 370, top: 480, bottom: 518 }, 844, 1, {
    expectedLastText: '/rsi-cmd-24',
    actualLastText: '/rsi-cmd-23',
    styleVisible: true,
  });
  assert.equal(wrongLastItem.ok, false);
  assert.match(wrongLastItem.reason, /\/rsi-cmd-24/);

  const notAtBottom = checkScrollableMenuLastItem(menu, { left: 20, right: 370, top: 480, bottom: 518 }, 844, 1, {
    reachedBottom: false,
  });
  assert.equal(notAtBottom.ok, false);
  assert.match(notAtBottom.reason, /bottom/);
});

test('createRuntimeErrorCollector handles pageerror, console.error, and stateful global RegExp patterns', () => {
  const collector = createRuntimeErrorCollector({ ignoreConsolePatterns: [/502 \(Bad Gateway\)/g] });
  collector.recordConsoleError('Failed to load resource: 502 (Bad Gateway)');
  collector.recordConsoleError('Failed to load resource: 502 (Bad Gateway)');
  assert.deepEqual(collector.errors(), []);

  collector.recordConsoleError('TypeError: undefined is not a function');
  collector.recordPageError('Uncaught ReferenceError: foo is not defined');
  assert.equal(collector.errors().length, 2);
  assert.throws(() => collector.assertClean('390x844 dark'), /TypeError|ReferenceError/);
});
