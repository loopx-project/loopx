// A local login belongs to the browser profile. A temporary link opened over it
// belongs to that tab only, including on reload. Never persist a second owner key.
const TOKEN_KEY = 'calli.token';
const TAB_KEY = 'calli.link';
let memoryLogin: string | undefined;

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
function tabLogin(): string | null {
  if (memoryLogin !== undefined) return memoryLogin;
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage.getItem(TAB_KEY);
  } catch { return ''; }
}

export function hasTabLogin(): boolean {
  return tabLogin() !== null;
}

export function loadToken(): string {
  return tabLogin() ?? saved();
}

/** A link opened over a device account must never load a profile cache on
 * reload or publish its own reads to another tab. Callers handle blocked storage. */
export function loginCacheStorage(): Storage {
  if (memoryLogin !== undefined) throw new Error('Session storage unavailable');
  return hasTabLogin() ? sessionStorage : localStorage;
}

export function savedLocalLogin(link: string): string {
  if (!link.startsWith('wl_') || link !== loadToken() || typeof location === 'undefined'
      || !canImportLocalLogin(location.origin)) return '';
  const device = saved();
  return device.startsWith('wl_') ? '' : device;
}

export function storeLogin(token: string, rejected = false): void {
  const keepTab = !token && rejected && hasTabLogin();
  memoryLogin = undefined;
  try {
    const device = saved();
    if (keepTab || (token.startsWith('wl_') && device && !device.startsWith('wl_')
        && typeof location !== 'undefined' && canImportLocalLogin(location.origin))) {
      sessionStorage.setItem(TAB_KEY, token);
      return;
    }
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
    if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(TAB_KEY);
  } catch {
    // A full tab store must not send incoming reads to the saved account.
    memoryLogin = token;
  }
}

export function containsLogin(raw: string): boolean {
  return [saved(), loadToken()].some(token => token.length >= 8
    && (raw.includes(token) || raw.includes(encodeURIComponent(token))));
}
