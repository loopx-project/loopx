import { linkTarget } from './paths';

/** Child -> parent announcement sent once when Workbench boots inside an iframe. */
export const EMBED_READY_MESSAGE = 'loopx-workbench:embed-ready';
/** Parent -> child capability announcement opting into delegated external link opens. */
export const HOST_CAPABILITIES_MESSAGE = 'loopx-workbench:host-capabilities';
/** Child -> parent request to open a verified external URL in the host browser. */
export const OPEN_LINK_MESSAGE = 'loopx-workbench:open-link';

export interface AnchorLike {
  getAttribute(name: string): string | null;
  hasAttribute(name: string): boolean;
  closest?(selector: string): unknown;
}

interface ClosestLike {
  closest?(selector: string): AnchorLike | null;
}

interface ClickEventLike {
  target: EventTarget | null;
  button: number;
  metaKey: boolean;
  ctrlKey: boolean;
  shiftKey: boolean;
  altKey: boolean;
  readonly defaultPrevented: boolean;
  preventDefault(): void;
}

interface MessageEventLike {
  data: unknown;
  source: unknown;
  origin: string;
}

interface WindowLike {
  parent: { postMessage(message: unknown, targetOrigin: string): void } | null;
  location?: { origin?: string };
  addEventListener(type: 'message', listener: (event: MessageEventLike) => void): void;
  removeEventListener(type: 'message', listener: (event: MessageEventLike) => void): void;
}

interface DocumentLike {
  addEventListener(type: 'click', listener: (event: ClickEventLike) => void, capture?: boolean): void;
  removeEventListener(type: 'click', listener: (event: ClickEventLike) => void, capture?: boolean): void;
}

function closestAnchor(target: EventTarget | null): AnchorLike | null {
  if (!target || typeof target !== 'object') return null;
  const direct = target as ClosestLike;
  if (typeof direct.closest === 'function') return direct.closest('a[href]');
  if ('parentElement' in target) {
    const parent = (target as { parentElement?: ClosestLike | null }).parentElement;
    if (parent && typeof parent.closest === 'function') return parent.closest('a[href]');
  }
  return null;
}

/**
 * Returns the external URL that an embedded host should open for `anchor`, or `null` when the
 * link should stay handled by the browser or Workbench itself (downloads, in-app navigation,
 * custom entity/file/thread schemes, or unsafe protocols).
 */
export function externalLinkUrl(anchor: AnchorLike, currentOrigin: string): string | null {
  if (anchor.hasAttribute('download')) return null;
  if (anchor.hasAttribute('data-no-embedded-open') || (typeof anchor.closest === 'function' && anchor.closest('[data-no-embedded-open]'))) {
    return null;
  }
  const rawHref = anchor.getAttribute('href') ?? '';
  if (/[\u0000-\u001f\u007f]/.test(rawHref)) return null;
  const target = linkTarget(rawHref);
  if (target.kind !== 'web') return null;

  if (/^(?:mailto:|tel:)/i.test(target.url)) {
    const colon = target.url.indexOf(':');
    return target.url.slice(colon + 1).trim() ? target.url : null;
  }

  let parsed: URL;
  try {
    parsed = new URL(target.url);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;

  const opensBlank = (anchor.getAttribute('target') ?? '').trim().toLowerCase() === '_blank';
  const sameOrigin = Boolean(currentOrigin && currentOrigin !== 'null' && parsed.origin === currentOrigin);
  if (sameOrigin && !opensBlank) return null;

  return parsed.href;
}

/**
 * Bridges external link clicks to an embedding host frame that opts into Workbench's
 * `loopx-workbench:embed-ready` / `host-capabilities` / `open-link` postMessage contract
 * (served with an explicit `LOOPX_WORKBENCH_FRAME_ANCESTORS` allowlist on the daemon).
 * Runs in capture phase so React `stopPropagation()` inside dialogs/drawers cannot block
 * external Markdown links; custom-handled anchors can opt out with `data-no-embedded-open`.
 * In standalone browser tabs and ordinary iframes that do not advertise `openLink: true`,
 * native anchor navigation is untouched.
 */
export function installEmbeddedLinkBridge(
  win: WindowLike | undefined = typeof window !== 'undefined' ? (window as unknown as WindowLike) : undefined,
  doc: DocumentLike | undefined = typeof document !== 'undefined' ? (document as unknown as DocumentLike) : undefined,
): () => void {
  if (!win || !doc || !win.parent || win.parent === (win as unknown)) {
    return () => undefined;
  }

  let hostOpenLink = false;
  let hostOrigin = '*';

  const onMessage = (event: MessageEventLike) => {
    if (!win.parent || event.source !== win.parent) return;
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    const record = data as { type?: unknown; openLink?: unknown };
    if (record.type !== HOST_CAPABILITIES_MESSAGE) return;
    hostOpenLink = record.openLink === true;
    hostOrigin = typeof event.origin === 'string' && event.origin && event.origin !== 'null' ? event.origin : '*';
  };

  const onClick = (event: ClickEventLike) => {
    if (!hostOpenLink || !win.parent) return;
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const anchor = closestAnchor(event.target);
    if (!anchor) return;
    const url = externalLinkUrl(anchor, win.location?.origin ?? '');
    if (!url) return;
    try {
      win.parent.postMessage({ type: OPEN_LINK_MESSAGE, url }, hostOrigin);
      event.preventDefault();
    } catch {
      // Leave default browser navigation intact if posting to the parent fails.
    }
  };

  win.addEventListener('message', onMessage);
  // Capture phase so React 18 `stopPropagation()` on dialogs/drawers/panels cannot block external link delegation.
  doc.addEventListener('click', onClick, true);

  try {
    win.parent.postMessage({ type: EMBED_READY_MESSAGE }, '*');
  } catch {
    // Ignore restricted parent postMessage environments.
  }

  return () => {
    win.removeEventListener('message', onMessage);
    doc.removeEventListener('click', onClick, true);
  };
}
