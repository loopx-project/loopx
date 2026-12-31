import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const surfaceCss = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');

test('composer-slot stays transparent and .scroller extends behind it with matching bottom clearance', () => {
  const scrollerBodies = [...surfaceCss.matchAll(/\.main:has\(> \.composer-slot\) > \.scroller\s*\{([^}]*)\}/g)].map(m => m[1]!);
  assert.ok(scrollerBodies.length > 0, '.main:has(> .composer-slot) > .scroller rule exists');
  const overlapBody = scrollerBodies.find(b => b.includes('margin-bottom:'));
  assert.ok(overlapBody, 'margin-bottom rule on .main:has(> .composer-slot) > .scroller exists');
  assert.match(overlapBody!, /margin-bottom:\s*calc\(-1 \* var\(--chat-bottom-overlap,\s*0px\)\)/,
    '.scroller must extend behind .composer-slot via negative --chat-bottom-overlap margin');
  assert.match(overlapBody!, /padding-bottom:\s*calc\(var\(--chat-bottom-overlap,\s*0px\)\s*\+\s*var\(--composer-clear,\s*24px\)\)/,
    '.scroller must reserve matching bottom clearance so the last line scrolls clear above floating chrome');

  const slotRule = surfaceCss.match(/\.composer-slot\s*\{([^}]*)\}/);
  assert.ok(slotRule, '.composer-slot rule exists in workbench-surface.css');
  const body = slotRule![1]!;
  assert.match(body, /background:\s*transparent\s*!important/, '.composer-slot must not paint an opaque slab over .scroller');
  assert.match(body, /pointer-events:\s*none/, 'empty .composer-slot areas must pass touch/scroll through to .scroller');
  assert.match(surfaceCss, /\.composer-slot::before,\s*\n\.composer-slot::after\s*\{\s*display:\s*none\s*!important;\s*\}/,
    '.composer-slot must not draw a solid white fog curtain above the pill row');
});

test('interactive controls inside composer-slot opt back into pointer-events and jump-anchor stacks above composer-slot', () => {
  const autoBlock = surfaceCss.match(/\.composer-slot \.composer-box,[\s\S]*?pointer-events:\s*auto;\s*\}/);
  assert.ok(autoBlock, 'interactive composer-slot controls restore pointer-events: auto');
  for (const selector of ['.wb-sup-pill', '.wb-sup-card', '.goal-todo-dock', '.action-sheet', 'button', 'textarea']) {
    assert.ok(autoBlock![0].includes(selector), `pointer-events: auto list must include ${selector}`);
  }
  const slotZ = Number(surfaceCss.match(/\.composer-slot\s*\{[^}]*z-index:\s*(\d+)/)?.[1] ?? 0);
  const jumpZ = Number(surfaceCss.match(/\.jump-anchor\s*\{[^}]*z-index:\s*(\d+)/)?.[1] ?? 0);
  assert.ok(jumpZ > slotZ, `jump-anchor z-index (${jumpZ}) must exceed composer-slot z-index (${slotZ}) so jump-btn is never clipped`);
  const jumpBtnRule = surfaceCss.match(/\.jump-anchor > \.jump-btn\s*\{([^}]*)\}/);
  assert.ok(jumpBtnRule, '.jump-anchor > .jump-btn rule exists');
  assert.match(jumpBtnRule![1]!, /background:\s*var\(--surface\)\s*!important/, 'floating jump-btn must stay opaque over scrolling text');
});

test('floating dark-mode supervision pills use opaque surface blends instead of semi-transparent rgba over scrolling text', () => {
  const darkNeeds = [...surfaceCss.matchAll(/\.wb-sup-pill\.is-needs\s*\{([^}]*)\}/g)].map(m => m[1]);
  assert.ok(darkNeeds.length >= 2, 'light and dark .wb-sup-pill.is-needs rules exist');
  for (const body of darkNeeds) {
    assert.doesNotMatch(body, /background:\s*rgba\(/, 'floating .wb-sup-pill.is-needs must stay opaque over scrolling text');
  }
});
