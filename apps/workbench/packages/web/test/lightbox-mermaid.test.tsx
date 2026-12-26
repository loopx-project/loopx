import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { Lightbox } from '../src/components/Lightbox';

function installDomStubs(t: test.TestContext) {
  const prevWindow = (globalThis as { window?: unknown }).window;
  const prevDocument = (globalThis as { document?: unknown }).document;
  (globalThis as { window?: unknown }).window = {
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  (globalThis as { document?: unknown }).document = {
    activeElement: null,
    body: { style: { overflow: '' } },
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  t.after(() => {
    if (prevWindow === undefined) delete (globalThis as { window?: unknown }).window;
    else (globalThis as { window?: unknown }).window = prevWindow;
    if (prevDocument === undefined) delete (globalThis as { document?: unknown }).document;
    else (globalThis as { document?: unknown }).document = prevDocument;
  });
}

test('Lightbox keeps inline Mermaid SVG visible after mount effects flush and scales vector diagrams to stage', async t => {
  installDomStubs(t);
  const svgMarkup = '<svg viewBox="0 0 382 613" xmlns="http://www.w3.org/2000/svg"><rect width="382" height="613" /></svg>';

  const createNodeMock = (element: React.ReactElement<{ className?: string }>) => {
    const cls = String(element.props?.className ?? '');
    if (cls.includes('lightbox-stage')) {
      return {
        clientWidth: 1408,
        clientHeight: 814,
        getBoundingClientRect: () => ({ left: 0, top: 0, width: 1408, height: 814 }),
      };
    }
    if (cls.includes('lightbox-vector')) {
      return {
        offsetWidth: 507,
        offsetHeight: 814,
        querySelector: (selector: string) =>
          selector === 'svg' ? { viewBox: { baseVal: { width: 382, height: 613 } } } : null,
      };
    }
    if (cls.includes('lightbox')) {
      return {
        addEventListener: () => {},
        removeEventListener: () => {},
        querySelector: () => null,
        querySelectorAll: () => [],
      };
    }
    return null;
  };

  let renderer!: ReturnType<typeof create>;
  await act(async () => {
    renderer = create(
      React.createElement(Lightbox, { svg: svgMarkup, portal: false, onClose: () => {} }),
      { createNodeMock },
    );
  });

  const vectorDiv = renderer.root.find(node => node.props.className === 'lightbox-vector');
  const style = vectorDiv.props.style as { width?: number; height?: number; visibility?: string };
  assert.notEqual(style.visibility, 'hidden', 'Mermaid diagram must not remain hidden after effects flush');
  assert.equal(style.width, 507);
  assert.equal(style.height, 814);

  await act(async () => { renderer.unmount(); });
});

test('Lightbox falls back to SVG bounding box when viewBox is absent', async t => {
  installDomStubs(t);
  const svgMarkup = '<svg xmlns="http://www.w3.org/2000/svg"><rect width="400" height="200" /></svg>';

  const createNodeMock = (element: React.ReactElement<{ className?: string }>) => {
    const cls = String(element.props?.className ?? '');
    if (cls.includes('lightbox-stage')) {
      return { clientWidth: 1000, clientHeight: 600 };
    }
    if (cls.includes('lightbox-vector')) {
      return {
        querySelector: (selector: string) =>
          selector === 'svg'
            ? { viewBox: { baseVal: { width: 0, height: 0 } }, getBoundingClientRect: () => ({ width: 400, height: 200 }) }
            : null,
      };
    }
    if (cls.includes('lightbox')) {
      return {
        addEventListener: () => {},
        removeEventListener: () => {},
        querySelector: () => null,
        querySelectorAll: () => [],
      };
    }
    return null;
  };

  let renderer!: ReturnType<typeof create>;
  await act(async () => {
    renderer = create(
      React.createElement(Lightbox, { svg: svgMarkup, portal: false, onClose: () => {} }),
      { createNodeMock },
    );
  });

  const vectorDiv = renderer.root.find(node => node.props.className === 'lightbox-vector');
  const style = vectorDiv.props.style as { width?: number; height?: number; visibility?: string };
  assert.notEqual(style.visibility, 'hidden');
  assert.equal(style.width, 1000);
  assert.equal(style.height, 500);

  await act(async () => { renderer.unmount(); });
});
