// A local login belongs to the browser profile. A temporary link opened over it
// belongs to that tab only, including on reload. Never persist a second owner key.
const TOKEN_KEY = 'calli.token';
const TAB_KEY = 'calli.link';

export function canImportLocalLogin(origin: string): boolean {
  try {
    const url = new URL(origin);
    return (url.protocol === 'http:' || url.protocol === 'https:')
      && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  } catch { return false; }
}

function saved(): string {
  try { return localStorage.getItem(TOKEN_KEY) ?? ''; } catch { return ''; }
}

/** An empty tab marker keeps a rejected link signed out, including after F5. */
export function loadToken(): string {
  try {
    return (typeof sessionStorage === 'undefined' ? null : sessionStorage.getItem(TAB_KEY)) ?? saved();
  } catch { return ''; }
}

/** A link opened over a device account must never load a profile cache on
 * reload or publish its own reads to another tab. Callers handle blocked storage. */
export function loginCacheStorage(): Storage {
  return typeof sessionStorage !== 'undefined' && sessionStorage.getItem(TAB_KEY) !== null
    ? sessionStorage : localStorage;
}

export function savedLocalLogin(link: string): string {
  if (!link.startsWith('wl_') || link !== loadToken() || typeof location === 'undefined'
      || !canImportLocalLogin(location.origin)) return '';
  const device = saved();
  return device.startsWith('wl_') ? '' : device;
}

export function storeLogin(token: string, rejected = false): void {
  try {
    const device = saved();
    if (token.startsWith('wl_') && device && !device.startsWith('wl_')
        && typeof location !== 'undefined' && canImportLocalLogin(location.origin)) {
      sessionStorage.setItem(TAB_KEY, token);
      return;
    }
    if (!token && rejected && typeof sessionStorage !== 'undefined' && sessionStorage.getItem(TAB_KEY) !== null) {
      sessionStorage.setItem(TAB_KEY, '');
      return;
    }
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
    if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(TAB_KEY);
  } catch {
    // The page keeps the incoming login in memory when storage is unavailable.
  }
}

export function containsLogin(raw: string): boolean {
  return [saved(), loadToken()].some(token => token.length >= 8
    && (raw.includes(token) || raw.includes(encodeURIComponent(token))));
}
