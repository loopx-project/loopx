import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  EMBED_READY_MESSAGE,
  HOST_CAPABILITIES_MESSAGE,
  OPEN_LINK_MESSAGE,
  externalLinkUrl,
  installEmbeddedLinkBridge,
  type AnchorLike,
} from '../src/embedded-links.js';

interface PostedMessage {
  payload: unknown;
  targetOrigin: string;
}

function makeAnchor(attrs: Record<string, string | null>): AnchorLike {
  return {
    getAttribute(name: string) {
      return Object.prototype.hasOwnProperty.call(attrs, name) ? attrs[name]! : null;
    },
    hasAttribute(name: string) {
      return Object.prototype.hasOwnProperty.call(attrs, name) && attrs[name] !== null;
    },
  };
}

function createFakeEmbeddedEnv(origin = 'http://127.0.0.1:8787') {
  const posted: PostedMessage[] = [];
  const winListeners = new Map<string, Set<(event: unknown) => void>>();
  const docListeners = new Map<string, Set<(event: unknown) => void>>();
  const docCaptureFlags: boolean[] = [];
  const docRemoveCaptureFlags: boolean[] = [];

  const parent = {
    postMessage(payload: unknown, targetOrigin: string) {
      posted.push({ payload, targetOrigin });
    },
  };

  const win = {
    parent,
    location: { origin },
    addEventListener(type: string, fn: (event: unknown) => void) {
      let set = winListeners.get(type);
      if (!set) {
        set = new Set();
        winListeners.set(type, set);
      }
      set.add(fn);
    },
    removeEventListener(type: string, fn: (event: unknown) => void) {
      winListeners.get(type)?.delete(fn);
    },
  };

  const doc = {
    addEventListener(type: string, fn: (event: unknown) => void, capture?: boolean) {
      docCaptureFlags.push(Boolean(capture));
      let set = docListeners.get(type);
      if (!set) {
        set = new Set();
        docListeners.set(type, set);
      }
      set.add(fn);
    },
    removeEventListener(type: string, fn: (event: unknown) => void, capture?: boolean) {
      docRemoveCaptureFlags.push(Boolean(capture));
      docListeners.get(type)?.delete(fn);
    },
  };

  const dispatchMessage = (data: unknown, source: unknown = parent, msgOrigin = 'null') => {
    for (const fn of winListeners.get('message') ?? []) {
      fn({ data, source, origin: msgOrigin });
    }
  };

  const dispatchClick = (
    anchor: AnchorLike | null,
    opts: Partial<{
      button: number;
      metaKey: boolean;
      ctrlKey: boolean;
      shiftKey: boolean;
      altKey: boolean;
      defaultPrevented: boolean;
      nestedTextNode: boolean;
    }> = {},
  ) => {
    let prevented = Boolean(opts.defaultPrevented);
    const closestObj = {
      closest(selector: string) {
        return selector === 'a[href]' ? anchor : null;
      },
    };
    const target = opts.nestedTextNode ? { parentElement: closestObj } : closestObj;
    const event = {
      target,
      button: opts.button ?? 0,
      metaKey: Boolean(opts.metaKey),
      ctrlKey: Boolean(opts.ctrlKey),
      shiftKey: Boolean(opts.shiftKey),
      altKey: Boolean(opts.altKey),
      get defaultPrevented() {
        return prevented;
      },
      preventDefault() {
        prevented = true;
      },
    };
    for (const fn of docListeners.get('click') ?? []) {
      fn(event);
    }
    return { prevented };
  };

  return { win, doc, parent, posted, winListeners, docListeners, docCaptureFlags, docRemoveCaptureFlags, dispatchMessage, dispatchClick };
}

test('externalLinkUrl matches external web links and rejects unsafe, download, and internal links', () => {
  const origin = 'http://127.0.0.1:8787';
  assert.equal(
    externalLinkUrl(makeAnchor({ href: 'https://github.com/loopx-project/loopx/pull/11907', target: '_blank' }), origin),
    'https://github.com/loopx-project/loopx/pull/11907',
  );
  assert.equal(
    externalLinkUrl(makeAnchor({ href: 'https://example.com/docs' }), origin),
    'https://example.com/docs',
  );
  assert.equal(
    externalLinkUrl(makeAnchor({ href: 'mailto:hello@example.com' }), origin),
    'mailto:hello@example.com',
  );
  assert.equal(
    externalLinkUrl(makeAnchor({ href: 'tel:+1234567890' }), origin),
    'tel:+1234567890',
  );
  assert.equal(
    externalLinkUrl(makeAnchor({ href: `${origin}/api/report`, target: '_blank' }), origin),
    `${origin}/api/report`,
  );
  // Same-origin non-_blank navigation stays inside the SPA.
  assert.equal(externalLinkUrl(makeAnchor({ href: `${origin}/#/thread/1` }), origin), null);
  // Downloads, anchors, custom schemes, empty mailto/tel, control chars, and unsafe schemes are never intercepted.
  assert.equal(externalLinkUrl(makeAnchor({ href: 'https://example.com/file.zip', target: '_blank', download: '' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: '#/todos' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'javascript:alert(1)', target: '_blank' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'data:text/html,<h1>x</h1>', target: '_blank' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'blob:https://example.com/id', target: '_blank' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'mailto:' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'tel:   ' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'https://example.com/\nfoo', target: '_blank' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'file:///tmp/a.md', target: '_blank' }), origin), null);
  assert.equal(externalLinkUrl(makeAnchor({ href: 'task://task_1' }), origin), null);
});

test('installEmbeddedLinkBridge is a no-op in a top-level browser window', () => {
  const { win, doc, posted, winListeners, docListeners } = createFakeEmbeddedEnv();
  const topWin = { ...win, parent: undefined as unknown };
  topWin.parent = topWin;
  const dispose = installEmbeddedLinkBridge(topWin as never, doc as never);
  assert.deepEqual(posted, []);
  assert.equal(winListeners.size, 0);
  assert.equal(docListeners.size, 0);
  dispose();
});

test('embedded iframe without host openLink capability leaves native link clicks untouched', () => {
  const env = createFakeEmbeddedEnv();
  const dispose = installEmbeddedLinkBridge(env.win as never, env.doc as never);
  assert.deepEqual(env.posted, [{ payload: { type: EMBED_READY_MESSAGE }, targetOrigin: '*' }]);

  const res = env.dispatchClick(makeAnchor({ href: 'https://github.com/loopx-project/loopx/pull/11907', target: '_blank' }));
  assert.equal(res.prevented, false);
  assert.equal(env.posted.length, 1);
  dispose();
});

test('embedded iframe with host openLink capability delegates external clicks and respects opaque/explicit origins', () => {
  const env = createFakeEmbeddedEnv();
  const dispose = installEmbeddedLinkBridge(env.win as never, env.doc as never);

  // Spoofed message from a non-parent window is ignored.
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: true }, {}, 'https://evil.example');
  const blocked = env.dispatchClick(makeAnchor({ href: 'https://github.com/loopx-project/loopx/pull/11907', target: '_blank' }));
  assert.equal(blocked.prevented, false);

  // Opaque-origin host (e.g. sandboxed MCP App iframe) advertises openLink capability.
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: true }, env.parent, 'null');
  const clicked = env.dispatchClick(
    makeAnchor({ href: 'https://github.com/loopx-project/loopx/pull/11907', target: '_blank' }),
    { nestedTextNode: true },
  );
  assert.equal(clicked.prevented, true);
  assert.deepEqual(env.posted.at(-1), {
    payload: { type: OPEN_LINK_MESSAGE, url: 'https://github.com/loopx-project/loopx/pull/11907' },
    targetOrigin: '*',
  });

  // Explicit parent origin is preserved as postMessage targetOrigin.
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: true }, env.parent, 'https://host.example');
  const clickedExplicit = env.dispatchClick(
    makeAnchor({ href: 'https://docs.example.com/guide', target: '_blank' }),
  );
  assert.equal(clickedExplicit.prevented, true);
  assert.deepEqual(env.posted.at(-1), {
    payload: { type: OPEN_LINK_MESSAGE, url: 'https://docs.example.com/guide' },
    targetOrigin: 'https://host.example',
  });

  // Modifier clicks, non-primary button clicks, opt-out anchors, and already-prevented clicks are untouched.
  const countBefore = env.posted.length;
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { metaKey: true }).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { ctrlKey: true }).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { shiftKey: true }).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { altKey: true }).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { button: 1 }).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank', 'data-no-embedded-open': '' })).prevented, false);
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' }), { defaultPrevented: true }).prevented, true);
  assert.equal(env.posted.length, countBefore);

  // Revoking capability stops interception.
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: false }, env.parent, 'https://host.example');
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' })).prevented, false);
  assert.equal(env.posted.length, countBefore);

  // Re-enable, then simulate postMessage throwing: default navigation must remain intact.
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: true }, env.parent, 'https://host.example');
  const origPost = env.parent.postMessage;
  env.parent.postMessage = () => { throw new Error('parent unavailable'); };
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' })).prevented, false);
  env.parent.postMessage = origPost;

  // Detached parent (win.parent === null) does not swallow clicks or accept null-source messages.
  (env.win as { parent: unknown }).parent = null;
  assert.equal(env.dispatchClick(makeAnchor({ href: 'https://example.com', target: '_blank' })).prevented, false);
  env.dispatchMessage({ type: HOST_CAPABILITIES_MESSAGE, openLink: true }, null, 'https://evil.example');

  // Capture-phase registration survives stopPropagation() in React 18 dialogs/drawers and cleans up identically.
  assert.deepEqual(env.docCaptureFlags, [true]);
  dispose();
  assert.deepEqual(env.docRemoveCaptureFlags, [true]);
  assert.equal(env.winListeners.get('message')?.size ?? 0, 0);
  assert.equal(env.docListeners.get('click')?.size ?? 0, 0);
});
