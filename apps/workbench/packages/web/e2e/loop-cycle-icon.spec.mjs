import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import { launchBrowser } from '../../e2e/harness.mjs';

test('orbital status motion changes visible pixels at brand sizes and stops under reduced motion', async () => {
  const vite = await createServer({
    root: fileURLToPath(new URL('../', import.meta.url)),
    server: { port: 0, host: '127.0.0.1' },
    plugins: [{ name: 'icon-motion-fixture', enforce: 'pre', transform(_code, id) {
      if (!id.endsWith('/src/main.tsx')) return;
      return `
        import React from 'react';
        import { createRoot } from 'react-dom/client';
        import { LoopCycleIcon } from './components/LoopCycleIcon';
        import './workbench-surface.css';
        const root = createRoot(document.getElementById('root'));
        window.renderIcon = (state, size) => root.render(React.createElement(LoopCycleIcon, { state, size }));
        window.renderIcon('idle', 18);
      `;
    } }],
  });
  await vite.listen();
  let browser;
  try {
    browser = await launchBrowser();
    const base = `http://127.0.0.1:${vite.httpServer.address().port}`;
    for (const theme of ['light', 'dark']) {
      const context = await browser.newContext({ colorScheme: theme, viewport: { width: 400, height: 200 } });
      try {
        const page = await context.newPage();
        await page.goto(base);
        await page.locator('[data-testid="loop-cycle-icon"]').waitFor();
        await page.addStyleTag({ content: `body{margin:0;padding:8px;background:${theme === 'dark' ? '#1b1a1f' : '#fff'}}` });
        for (const size of [18, 40, 44]) for (const state of ['idle', 'settled', 'running', 'needs_you']) {
          await page.evaluate(({ state, size }) => window.renderIcon(state, size), { state, size });
          const icon = page.locator('[data-testid="loop-cycle-icon"]');
          await page.waitForFunction(({ state, size }) => {
            const svg = document.querySelector('[data-testid="loop-cycle-icon"]');
            return svg?.dataset.loopCycleState === state && Number(svg.getAttribute('width')) === size;
          }, { state, size });
          assert.equal(await icon.locator('circle').count(), 3);
          const count = await icon.evaluate(el => el.getAnimations({ subtree: true }).length);
          if (state === 'idle' || state === 'settled') {
            assert.equal(count, 0, `${theme}/${size}/${state} is quiet`);
            continue;
          }
          assert.equal(count, 1, `${theme}/${size}/${state} has state motion`);
          assert.equal(await icon.evaluate(el => el.getAnimations({ subtree: true })[0].playState), 'running');
          const frames = [];
          for (const time of [0, state === 'running' ? 500 : 1300]) {
            await icon.evaluate((el, time) => {
              for (const animation of el.getAnimations({ subtree: true })) { animation.pause(); animation.currentTime = time; }
            }, time);
            frames.push((await icon.screenshot()).toString('base64'));
          }
          const changedPixels = await page.evaluate(async frames => {
            const images = await Promise.all(frames.map(async frame => {
              const image = new Image(); image.src = 'data:image/png;base64,' + frame; await image.decode(); return image;
            }));
            const canvas = document.createElement('canvas'); canvas.width = images[0].width; canvas.height = images[0].height;
            const ctx = canvas.getContext('2d');
            const pixels = images.map(image => { ctx.clearRect(0, 0, canvas.width, canvas.height); ctx.drawImage(image, 0, 0); return ctx.getImageData(0, 0, canvas.width, canvas.height).data; });
            let changed = 0;
            for (let i = 0; i < pixels[0].length; i += 4) {
              if ([0, 1, 2, 3].some(c => pixels[0][i + c] !== pixels[1][i + c])) changed++;
            }
            return changed;
          }, frames);
          assert.ok(changedPixels > 0, `${theme}/${size}/${state} motion must change rendered pixels`);
          await page.emulateMedia({ reducedMotion: 'reduce' });
          assert.equal(await icon.evaluate(el => el.getAnimations({ subtree: true }).length), 0);
          await page.emulateMedia({ reducedMotion: 'no-preference' });
        }
      } finally { await context.close(); }
    }
  } finally { await browser?.close(); await vite.close(); }
});
