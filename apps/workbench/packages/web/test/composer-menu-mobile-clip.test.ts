import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

// QA round 1 (P2): on a 390px viewport a tall '+' menu clipped its last item because
// .composer-menu-list was the scroll region but did not participate as a growing flex item.
const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');

test('composer-menu-list is a growing, zero-min-height scroll flex item so the last item is reachable', () => {
  const rule = styles.match(/\.composer-menu-list\s*\{([^}]*)\}/);
  assert.ok(rule, '.composer-menu-list rule exists');
  const body = rule![1]!;
  assert.match(body, /flex:\s*1 1 auto/, 'menu list must flex-grow within the capped column panel');
  assert.match(body, /min-height:\s*0/, 'menu list must be allowed to shrink below content height');
  assert.match(body, /overflow-y:\s*auto/, 'menu list scrolls internally once capped');
});

test('the add-menu panel is a capped flex column that hands scrolling to its list', () => {
  const panel = styles.match(/\.pop > \.pop-panel\.composer-add-menu\s*\{([\s\S]*?)\}/);
  assert.ok(panel, '.composer-add-menu panel rule exists');
  const body = panel![1]!;
  assert.match(body, /display:\s*flex/);
  assert.match(body, /flex-direction:\s*column/);
  assert.match(body, /max-height:\s*60dvh/);
  assert.match(body, /overflow:\s*hidden/);
});
