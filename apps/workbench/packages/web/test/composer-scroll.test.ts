import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  COMPOSER_DRAFT_NON_TEXT_SELECTOR,
  COMPOSER_MIN_SCROLLABLE_PX,
  COMPOSER_SCROLL_THRESHOLD_PX,
  decideComposerCollapse,
  shouldForceComposerOpen,
  shouldKeepComposerOpen,
  type ComposerForceOpenOptions,
} from '../src/composer-scroll.ts';

const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');
const surfaceCss = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
const LONG_THREAD = 1600;
const NO_FORCE_OPEN: ComposerForceOpenOptions = {
  mainDockOpen: false,
  voiceActive: false,
  voiceError: false,
  waitingOnAction: false,
  needsUserGate: false,
  handoffActive: false,
  pendingNote: false,
  pendingReference: false,
  pendingDiscussion: false,
};

test('scrolling up from bottom to read history collapses the composer past threshold', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 1500 },
    1440,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(result.collapsed, true);
  assert.equal(result.lastScrollTop, 1440);
});

test('continuing to scroll down through a long reply away from bottom keeps the composer collapsed', () => {
  const result = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 800 },
    960,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(result.collapsed, true);
  assert.equal(result.lastScrollTop, 960);
});

test('scrolling down after manually reopening mid-history collapses again once past threshold', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 800 },
    860,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(result.collapsed, true);
  assert.equal(result.lastScrollTop, 860);
});

test('reaching nearBottom always restores the composer', () => {
  const result = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 1200 },
    1580,
    { userInitiated: true, keepOpen: false, nearBottom: true, maxScrollTop: LONG_THREAD },
  );
  assert.equal(result.collapsed, false);
  assert.equal(result.lastScrollTop, 1580);
});

test('small scroll jitter below threshold preserves state and anchor', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 1000 },
    1000 - (COMPOSER_SCROLL_THRESHOLD_PX - 4),
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(result.collapsed, false);
  assert.equal(result.lastScrollTop, 1000);
});

test('programmatic scrolls preserve collapsed state mid-read instead of yanking composer open', () => {
  const staysCollapsed = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 600 },
    640,
    { userInitiated: false, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(staysCollapsed.collapsed, true);
  assert.equal(staysCollapsed.lastScrollTop, 640);

  const staysExpanded = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 600 },
    200,
    { userInitiated: false, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(staysExpanded.collapsed, false);
  assert.equal(staysExpanded.lastScrollTop, 200);
});

test('keepOpen (focus, draft, open drawer, approval, voice) always keeps composer expanded', () => {
  const expanded = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 1200 },
    800,
    { userInitiated: true, keepOpen: true, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(expanded.collapsed, false);

  const restored = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 800 },
    700,
    { userInitiated: true, keepOpen: true, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(restored.collapsed, false);
});

test('short conversations below min scrollable distance never collapse', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 100 },
    20,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: COMPOSER_MIN_SCROLLABLE_PX - 20 },
  );
  assert.equal(result.collapsed, false);
});

test('iOS Safari overscroll bounce outside [0, maxScrollTop] is clamped and never triggers false collapse', () => {
  const topBounce = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 0 },
    -42,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(topBounce.collapsed, false);
  assert.equal(topBounce.lastScrollTop, 0);

  const bottomBounce = decideComposerCollapse(
    { collapsed: false, lastScrollTop: LONG_THREAD },
    LONG_THREAD + 38,
    { userInitiated: true, keepOpen: false, nearBottom: false, maxScrollTop: LONG_THREAD },
  );
  assert.equal(bottomBounce.collapsed, false);
  assert.equal(bottomBounce.lastScrollTop, LONG_THREAD);
});

test('shouldForceComposerOpen unlocks the slot for approvals, Goal gates, handoffs, and incoming composer intents', () => {
  assert.equal(shouldForceComposerOpen(NO_FORCE_OPEN), false);
  for (const key of [
    'mainDockOpen',
    'voiceActive',
    'voiceError',
    'waitingOnAction',
    'needsUserGate',
    'handoffActive',
    'pendingNote',
    'pendingReference',
    'pendingDiscussion',
  ] as const) {
    assert.equal(
      shouldForceComposerOpen({ ...NO_FORCE_OPEN, [key]: true }),
      true,
      `${key} must force the composer slot open without waiting for scroll`,
    );
  }
});

test('shouldKeepComposerOpen combines forced-open states with focus, non-text/text draft, and open overlays', () => {
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, focused: false, hasDraft: false, hasOpenOverlay: false }),
    false,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, waitingOnAction: true, focused: false, hasDraft: false, hasOpenOverlay: false }),
    true,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, needsUserGate: true, focused: false, hasDraft: false, hasOpenOverlay: false }),
    true,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, handoffActive: true, focused: false, hasDraft: false, hasOpenOverlay: false }),
    true,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, focused: false, hasDraft: true, hasOpenOverlay: false }),
    true,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, focused: true, hasDraft: false, hasOpenOverlay: false }),
    true,
  );
  assert.equal(
    shouldKeepComposerOpen({ ...NO_FORCE_OPEN, focused: false, hasDraft: false, hasOpenOverlay: true }),
    true,
  );
  assert.match(COMPOSER_DRAFT_NON_TEXT_SELECTOR, /\.composer \.attachments/);
  assert.match(COMPOSER_DRAFT_NON_TEXT_SELECTOR, /\.composer \.context-references/);
  assert.match(COMPOSER_DRAFT_NON_TEXT_SELECTOR, /\.composer \.notes/);
});

test('App wiring derives zero-frame unlock, checks document selection menu, clears gesture on jump, and avoids stale focus ref', () => {
  assert.doesNotMatch(appSource, /composerFocusedRef/, 'stale focus ref must be replaced by document.activeElement check');
  assert.doesNotMatch(appSource, /mainRef\.current\?\.querySelector\('\.selection-menu\.docked'\)/, 'SelectionMenu renders outside <main>');
  assert.match(appSource, /document\.querySelector\('\.selection-menu\.docked'\)/, 'selection menu guard must query document');
  assert.match(appSource, /if \(slot\) slot\.inert = effectiveComposerCollapsed;/, 'inert must track effectiveComposerCollapsed');
  assert.match(appSource, /\[effectiveComposerCollapsed, selectedId, onPage, host, hostUp\]/, 'inert layout effect must track host alongside hostUp');
  assert.match(appSource, /const jumpToBottom = \(\) => \{[\s\S]{0,200}gesture\.current = \{ held: false, at: 0 \};/, 'jumpToBottom must clear gesture grace window');
  assert.match(appSource, /const expandComposer = useCallback\(\(\) => \{[\s\S]{0,200}if \(slot\) slot\.inert = false;/, 'expandComposer must clear inert synchronously before focusing');
  assert.match(appSource, /const quoteImage = useCallback\(\(image: NoteImage\) => \{\s*expandComposer\(\);/, 'quoteImage must unlock composer before setting noteSignal');
  assert.match(appSource, /onHandoff=\{[^}]*expandComposer\(\);/, 'onHandoff must unlock composer');
  assert.match(appSource, /if \(targetDraftKey === composerDraftKey\) expandComposer\(\);/, 'SelectionMenu note targeting active composer must unlock it');
});

test('CSS uses GPU transform collapse without resting containing block, blocks child pointer events, and keeps jump buttons side-by-side', () => {
  const baseRule = surfaceCss.match(/\.composer-slot\s*\{([^}]*)\}/);
  assert.ok(baseRule, '.composer-slot base rule exists');
  assert.doesNotMatch(baseRule![1]!, /\btransform\s*:/, 'expanded .composer-slot must not declare transform (breaks fixed non-portaled dialogs)');
  assert.doesNotMatch(baseRule![1]!, /\bwill-change\s*:/, 'expanded .composer-slot must not hold permanent will-change containing block');

  const collapsedRule = surfaceCss.match(/\.composer-slot\.is-collapsed\s*\{([^}]*)\}/);
  assert.ok(collapsedRule, '.composer-slot.is-collapsed rule exists');
  assert.match(collapsedRule![1]!, /transform:\s*translateY\(/, 'collapsed composer must animate via GPU transform, not max-height reflow');
  assert.doesNotMatch(collapsedRule![1]!, /max-height:/, 'collapsed composer must avoid max-height transition delay and ResizeObserver thrash');
  assert.match(surfaceCss, /\.composer-slot\.is-collapsed\s*\*\s*\{\s*pointer-events:\s*none\s*!important;/,
    'collapsed composer must disable pointer-events on all interactive children');

  const anchorRule = surfaceCss.match(/\.jump-anchor\s*\{([^}]*)\}/);
  assert.ok(anchorRule, '.jump-anchor rule exists');
  assert.match(anchorRule![1]!, /display:\s*flex/, '.jump-anchor must lay out restore and back-to-bottom buttons side-by-side');
  assert.match(anchorRule![1]!, /gap:\s*10px/, '.jump-anchor must keep explicit gap between floating buttons');

  const btnRule = surfaceCss.match(/\.jump-anchor > \.jump-btn\s*\{([^}]*)\}/);
  assert.ok(btnRule, '.jump-anchor > .jump-btn rule exists');
  assert.match(btnRule![1]!, /position:\s*relative/, 'jump-btn children must not stack on top of each other via position: absolute; left: 50%');
});
