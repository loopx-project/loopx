import assert from 'node:assert/strict';
import test from 'node:test';
import { decideComposerCollapse } from '../src/composer-scroll.ts';

test('scrolling up (history) restores the composer', () => {
  const result = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 400 },
    350,
    { userInitiated: true, focused: false, nearBottom: false },
  );
  assert.equal(result.collapsed, false);
  assert.equal(result.lastScrollTop, 350);
});

test('scrolling down away from bottom collapses the composer past threshold', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 100 },
    160,
    { userInitiated: true, focused: false, nearBottom: false },
  );
  assert.equal(result.collapsed, true);
  assert.equal(result.lastScrollTop, 160);
});

test('small scroll deltas below threshold do not toggle collapse', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 100 },
    106,
    { userInitiated: true, focused: false, nearBottom: false },
  );
  assert.equal(result.collapsed, false);
  assert.equal(result.lastScrollTop, 100);
});

test('a user-initiated scroll while the input is focused keeps the composer open', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 100 },
    500,
    { userInitiated: true, focused: true, nearBottom: false },
  );
  assert.equal(result.collapsed, false);
});

test('programmatic scroll never collapses the composer', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 0 },
    900,
    { userInitiated: false, focused: false, nearBottom: false },
  );
  assert.equal(result.collapsed, false);
});

test('scroll toward the bottom does not collapse when already near bottom', () => {
  const result = decideComposerCollapse(
    { collapsed: false, lastScrollTop: 800 },
    900,
    { userInitiated: true, focused: false, nearBottom: true },
  );
  assert.equal(result.collapsed, false);
});

test('collapsed state remains collapsed on downward scroll while reading and restores on upward scroll', () => {
  const down = decideComposerCollapse(
    { collapsed: true, lastScrollTop: 300 },
    400,
    { userInitiated: true, focused: false, nearBottom: false },
  );
  assert.equal(down.collapsed, true);
  const up = decideComposerCollapse(
    down,
    320,
    { userInitiated: true, focused: false, nearBottom: false },
  );
  assert.equal(up.collapsed, false);
});
