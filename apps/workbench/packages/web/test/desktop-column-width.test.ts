import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const surface = readFileSync(new URL('../src/workbench-surface.css', import.meta.url), 'utf8');
const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
const loopxCss = readFileSync(new URL('../src/loopx/loopx.css', import.meta.url), 'utf8');
const turnRuler = readFileSync(new URL('../src/components/TurnRuler.tsx', import.meta.url), 'utf8');

function clamp(min: number, val: number, max: number): number {
  return Math.max(min, Math.min(max, val));
}

function contentWFor(viewportW: number): number {
  if (viewportW >= 900) return 840;
  return 760;
}

function defaultSidebarW(viewportW: number): number {
  return Math.min(360, Math.max(288, Math.round(viewportW / 4)));
}

test('desktop widens --content-w uniformly to 840px at >= 900px without a 1600px jump while keeping mobile untouched', () => {
  assert.match(surface, /:root\s*\{[^}]*--content-w:\s*760px;/);
  assert.match(surface, /@media \(min-width: 900px\)\s*\{\s*:root\s*\{\s*--content-w:\s*840px;\s*\}/);
  assert.doesNotMatch(surface, /@media \(min-width: 1600px\)\s*\{\s*:root\s*\{\s*--content-w:\s*1060px;\s*\}\s*\}/);
  assert.doesNotMatch(surface, /--content-w:\s*(960|1060)px;/);
});

test('desktop composer, inline dock, and bars match scroller 24px inset and widen user bubbles without touching mobile', () => {
  assert.match(styles, /\.bubble\s*\{[^}]*max-width:\s*min\(85%, 600px\);/);
  assert.match(styles, /\.bubble-quote\s*\{[^}]*max-width:\s*min\(85%, 600px\);/);
  assert.match(styles, /\.sent-images\s*\{[^}]*max-width:\s*min\(85%, 600px\);/);

  const desktopBlock = surface.match(/@media \(min-width: 900px\)\s*\{\s*:root\s*\{\s*--content-w:\s*840px;[\s\S]*?\n\}/);
  assert.ok(desktopBlock, 'desktop >= 900px layout block exists');
  assert.match(desktopBlock[0], /\.composer-slot > \.composer\s*\{[^}]*max-width:\s*calc\(var\(--content-w\) \+ 48px\);[^}]*padding-left:\s*24px;[^}]*padding-right:\s*24px;/);
  assert.match(desktopBlock[0], /\.banner,\s*\.demo-bar,\s*\.notice-row,\s*\.agent-login-recovery\s*\{\s*width:\s*min\(var\(--content-w\), calc\(100% - 48px\)\);/);
  assert.match(desktopBlock[0], /\.bubble,\s*\.bubble-quote,\s*\.sent-images\s*\{\s*max-width:\s*min\(82%, 680px\);/);
  assert.match(desktopBlock[0], /\.message-edit,\s*\.sent-notes\s*\{\s*width:\s*min\(82%, 680px\);/);
  assert.match(surface, /@media \(min-width: 900px\)\s*\{\s*\.main-dock\.is-inline\s*\{\s*max-width:\s*calc\(var\(--content-w\) \+ 48px\);\s*padding:\s*0 24px;/);
});

test('overview-room and right-rail shifts derive dynamically from --content-w without stale fixed width constants', () => {
  assert.doesNotMatch(surface, /1544px|1488px/);
  assert.doesNotMatch(styles, /1500px/);

  assert.match(
    surface,
    /\.shell:has\(> \.wb-right-rail:not\(\.is-collapsed\)\):not\(:has\(> \.files-panel, > \.git-panel, > \.trace-side, > \.agent-panel\)\) > \.main\.lean:not\(\.overview-room\)\s*\{\s*--column-shift:\s*clamp\(0px, calc\(var\(--content-w\) \/ 2 \+ 60px - var\(--main-w, 0px\) \/ 2\), 18px\);/,
  );
  assert.match(
    surface,
    /\.main\.lean\.overview-room,\s*\.app\.sidebar-hidden \.main\.lean\.overview-room\s*\{\s*--column-shift:\s*clamp\(0px, calc\(var\(--content-w\) \/ 2 \+ 412px - var\(--main-w, 0px\) \/ 2\), 194px\);/,
  );
  assert.match(
    surface,
    /\.shell:has\(> \.wb-right-rail\.is-collapsed\) > \.main\.lean\.overview-room,\s*\.app\.sidebar-hidden \.shell:has\(> \.wb-right-rail\.is-collapsed\) > \.main\.lean\.overview-room\s*\{\s*--column-shift:\s*clamp\(0px, calc\(var\(--content-w\) \/ 2 \+ 382px - var\(--main-w, 0px\) \/ 2\), 179px\);/,
  );
  assert.match(
    styles,
    /\.main\.lean\.overview-room\s*\{\s*--column-shift:\s*max\(var\(--lean-shift\), clamp\(0px, calc\(var\(--content-w, 780px\) \/ 2 \+ 364px - var\(--main-w, 0px\) \/ 2\), 170px\)\);/,
  );
});

test('chat flow, composer, controller exchange, and TurnRuler track --content-w and --column-shift', () => {
  for (const selector of ['.chat-strip', '.chat-flow', '.chat-composer', '.chat-asks']) {
    assert.match(styles, new RegExp(`\\${selector}\\s*\\{[^}]*width:\\s*min\\(var\\(--content-w\\), 100%\\);`));
  }
  assert.match(loopxCss, /\.loopx-controller-exchange\s*\{[^}]*width:\s*min\(100%, var\(--content-w\)\);/);
  assert.match(styles, /\.turn-ruler\s*\{[^}]*left:\s*clamp\(6px, calc\(50% - var\(--column-shift, 0px\) - var\(--content-w\) \/ 2 - 44px\), 44px\);/);
  assert.match(turnRuler, /getPropertyValue\('--content-w'\)\)\s*\|\|\s*840/);
  assert.match(turnRuler, /setFits\(gutter >= 44\)/);
  assert.doesNotMatch(turnRuler, /clientWidth >= 840/);
});

test('column shift formulas guarantee non-overlapping clearance across desktop viewports and panel states', () => {
  const pad = 24;
  for (const viewportW of [1240, 1280, 1440, 1600, 1728, 1920]) {
    const contentW = contentWFor(viewportW);
    for (const sidebarHidden of [false, true]) {
      const mainW = sidebarHidden ? viewportW : viewportW - defaultSidebarW(viewportW);

      const states = [
        { name: 'rail-expanded', obstacleEdge: 50, targetClearance: 60, cap: 18 },
        { name: 'rail-collapsed', obstacleEdge: 22, targetClearance: 32, cap: 4 },
        { name: 'overview-rail-expanded', obstacleEdge: 400, targetClearance: 412, cap: 194 },
        { name: 'overview-rail-collapsed', obstacleEdge: 370, targetClearance: 382, cap: 179 },
      ];

      for (const state of states) {
        const shift = clamp(0, contentW / 2 + state.targetClearance - mainW / 2, state.cap);
        const innerW = mainW - 2 * shift;
        const colW = Math.min(contentW, innerW - 2 * pad);
        const leftInset = (innerW - colW) / 2;
        const rightClearance = 2 * shift + leftInset;

        assert.ok(colW >= 490, `${viewportW} ${state.name} sidebarHidden=${sidebarHidden}: readable column width (${colW})`);
        assert.ok(
          rightClearance >= state.obstacleEdge + 10,
          `${viewportW} ${state.name} sidebarHidden=${sidebarHidden}: clearance ${rightClearance} >= ${state.obstacleEdge + 10}`,
        );
        // When TurnRuler fits (leftInset >= 44), its right edge must never touch the thread left edge.
        if (leftInset >= 44) {
          const rulerLeft = clamp(6, mainW / 2 - shift - contentW / 2 - 44, 44);
          const rulerRight = rulerLeft + 34;
          assert.ok(
            rulerRight <= leftInset,
            `${viewportW} ${state.name} sidebarHidden=${sidebarHidden}: ruler right ${rulerRight} <= leftInset ${leftInset}`,
          );
        }
      }
    }
  }
});
