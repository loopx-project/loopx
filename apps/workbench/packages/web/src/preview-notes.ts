export interface PreviewPick {
  target: { selector: string; text: string; html?: string; rect: { x: number; y: number; width: number; height: number } };
  context: { title: string; url: string; theme: string; variant: string; revision: string; viewport: { width: number; height: number } };
}
export interface PreviewNote extends PreviewPick {
  id: string;
  page: string;
  at: string;
  comment: string;
  receipt: { turnId: string } | { queued: true; id: string } | null;
}
export interface PreviewPolicy {
  loopback: boolean;
  previewPort: number | null;
  allowedOrigins: string[];
}

/** A development server stays on its own origin, just like file previews. */
export function externalPreview(path: string, appOrigin: string): string | null {
  if (!/^https?:\/\//i.test(path)) return null;
  const url = new URL(path);
  if (url.username || url.password || url.origin === appOrigin) throw new Error('Preview must use a separate origin without credentials');
  return url.href;
}

/** Matches the daemon SPA CSP frame-src loopback allowlist (`127.0.0.1:*` and `localhost:*`). */
export function isLoopbackPreviewOrigin(rawUrl: string): boolean {
  try {
    const url = new URL(rawUrl);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return false;
    const host = url.hostname.toLowerCase();
    return host === '127.0.0.1' || host === 'localhost';
  } catch {
    return false;
  }
}

/** Matches W3C CSP3 `host-part` syntax (excludes IPv6 bracketed literals that browsers ignore in frame-src). */
const CSP_EMBEDDABLE_HOST = /^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*$/;

/** True when a preview URL's origin can be represented in a CSP3 `frame-src` directive. */
export function isCspEmbeddablePreviewUrl(rawUrl: string): boolean {
  if (!/^https?:\/\//i.test(rawUrl)) return true;
  try {
    return CSP_EMBEDDABLE_HOST.test(new URL(rawUrl).hostname);
  } catch {
    return false;
  }
}

/**
 * Mirrors the daemon SPA CSP frame-src authorization so PreviewPanel never mounts an iframe
 * that the browser will silently block as an opaque CSP error page.
 */
export function isApprovedExternalPreview(
  rawUrl: string,
  appOrigin: string,
  policy?: PreviewPolicy | null,
): boolean {
  const href = externalPreview(rawUrl, appOrigin);
  if (!href) return false;
  const target = new URL(href);
  if (!CSP_EMBEDDABLE_HOST.test(target.hostname)) return false;
  if ((policy?.loopback ?? true) && isLoopbackPreviewOrigin(href)) return true;
  if (policy?.previewPort && appOrigin) {
    try {
      const appUrl = new URL(appOrigin);
      const expectedPort = String(policy.previewPort);
      const targetPort = target.port || (target.protocol === 'https:' ? '443' : '80');
      if (target.hostname.toLowerCase() === appUrl.hostname.toLowerCase() && targetPort === expectedPort) {
        return true;
      }
    } catch {
      // ignore invalid appOrigin
    }
  }
  return Boolean(policy?.allowedOrigins?.includes(target.origin));
}
export function isPreviewPick(value: unknown): value is PreviewPick {
  const v = value as PreviewPick | null;
  if (!v || typeof v.target?.selector !== 'string' || v.target.selector.length > 1500 || typeof v.target.text !== 'string' || v.target.text.length > 300 || typeof v.target.html !== 'string' || v.target.html.length > 6000 || !v.context) return false;
  return ['title', 'url', 'theme', 'variant', 'revision'].every(key => typeof v.context[key as keyof PreviewPick['context']] === 'string') && [v.target.rect?.x, v.target.rect?.y, v.target.rect?.width, v.target.rect?.height, v.context.viewport?.width, v.context.viewport?.height].every(n => typeof n === 'number' && Number.isFinite(n) && Math.abs(n) <= 100000);
}
