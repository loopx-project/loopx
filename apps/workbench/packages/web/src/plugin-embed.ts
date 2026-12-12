import { useEffect, useRef, useState } from 'react';

export type PluginEmbedDetection = 'explicit_query' | 'vscode_webview' | 'iframe' | 'none';
export interface PluginEmbedContext {
  active: boolean;
  detection: PluginEmbedDetection;
  host: string | null;
  cwd: string | null;
  canExitToFull: boolean;
}

interface Signals {
  search: string;
  framed?: boolean;
  vscode?: boolean;
  referrer?: string;
  ancestors?: readonly string[];
}

const extension = /^(vscode-webview|chrome-extension|moz-extension):\/\/[\w.-]+(?:[/?#]|$)/i;
const text = (value: unknown, max = 4096): value is string =>
  typeof value === 'string' && !!value.trim() && value.length <= max && !/[\x00-\x1f\x7f]/.test(value);
const validGoal = (id: unknown): id is string => typeof id === 'string' && /^[\w][\w.-]{0,159}$/.test(id);
const directory = (value: unknown): value is string =>
  text(value) && /^(?:\/|[a-z]:[\\/])/i.test(value) && !value.startsWith('//');

export function detectPluginEmbed({ search, framed, vscode, referrer, ancestors = [] }: Signals): PluginEmbedContext {
  const query = new URLSearchParams(search);
  const embed = query.get('embed');
  const explicit = embed === 'plugin' || embed === '1' || query.get('surface') === 'plugin';
  const scheme = [referrer, ...ancestors].map(url => url?.match(extension)?.[1].toLowerCase()).find(Boolean);
  const webview = vscode || scheme === 'vscode-webview' ? 'vscode'
    : scheme === 'chrome-extension' ? 'chrome' : scheme === 'moz-extension' ? 'firefox' : null;
  const detection = embed === '0' || embed === 'full' ? 'none' : explicit ? 'explicit_query'
    : webview ? 'vscode_webview' : framed ? 'iframe' : 'none';
  const active = detection !== 'none';
  const host = query.get('host');
  const cwd = query.get('cwd');
  return {
    active, detection, canExitToFull: active,
    host: !active ? null : host && /^[\w.-]{1,64}$/.test(host) ? host : webview ?? (framed ? 'iframe' : null),
    cwd: active && directory(cwd) ? cwd : null,
  };
}

type Outbound =
  | { type: 'loopx:ready'; mode: 'plugin'; goalId: string | null }
  | { type: 'loopx:open-file'; path: string; goalId: string | null }
  | { type: 'loopx:discuss-item'; requestId: string; goalId: string; taskId?: string };
type CodeApi = { postMessage(message: Outbound): void };
type HostWindow = Window & { acquireVsCodeApi?: () => CodeApi };
const acquired = new WeakMap<Window, CodeApi>();

function signals(win: HostWindow): Signals {
  let framed = true;
  try { framed = win.self !== win.top; } catch { /* Cross-origin WindowProxy. */ }
  return { search: win.location.search, framed, vscode: typeof win.acquireVsCodeApi === 'function',
    referrer: win.document.referrer, ancestors: Array.from(win.location.ancestorOrigins ?? []) };
}

// A query host is a display hint only. Pin the immediate parent, never an outer ancestor.
function trustedOrigin(raw: string, self: string): string | null {
  try {
    const url = new URL(raw);
    if (extension.test(raw)) return url.protocol + '//' + url.host;
    if (/^https?:$/.test(url.protocol) && (url.origin === self ||
      ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))) return url.origin;
  } catch { /* Opaque or absent origin. */ }
  return null;
}

export function pluginFilePath(value: unknown): value is string {
  if (!text(value) || /^(?:[\\/]{2}|\/api\/)/i.test(value)) return false;
  return (!/^[a-z][\w+.-]*:/i.test(value) || /^[a-z]:[\\/]/i.test(value))
    && !/(^|[\\/])\.\.([\\/]|$)/.test(value) && value.trim() === value;
}

export function createPluginBridge(win: HostWindow, onCwd: (cwd: string) => void, onGoal: (id: string) => void) {
  let api = acquired.get(win);
  if (!api && typeof win.acquireVsCodeApi === 'function') {
    try {
      api = win.acquireVsCodeApi();
      acquired.set(win, api);
    } catch { /* Already acquired by another script; try the parent. */ }
  }
  const parent = win.parent !== win ? win.parent : null;
  const hint = win.location.ancestorOrigins?.[0] || win.document.referrer;
  let origin = hint ? trustedOrigin(hint, win.location.origin) : null;
  let pending: { id: string; timer: number } | undefined;
  let selected: string | null = null;
  const cancel = () => {
    if (pending) win.clearTimeout(pending.timer);
    pending = undefined;
  };
  const send = (message: Outbound) => {
    try {
      if (api) api.postMessage(message);
      else if (parent && (origin || !hint)) parent.postMessage(message, origin ?? win.location.origin);
      else return false;
      return true;
    } catch { return false; }
  };
  const receive = (event: MessageEvent) => {
    // VS Code dispatches a synthetic MessageEvent inside the webview.
    if (!(api && event.source === null && event.origin === '')) {
      if (!parent || event.source !== parent || !trustedOrigin(event.origin, win.location.origin)) return;
      if (!hint && !origin) origin = event.origin;
      if (event.origin !== origin) return;
    }
    const data = event.data;
    if (!data || typeof data !== 'object' || Array.isArray(data)) return;
    if (data.type === 'loopx:set-cwd' && directory(data.cwd)) {
      cancel();
      onCwd(data.cwd);
    } else if (data.type === 'loopx:select-goal' && validGoal(data.goalId)) {
      cancel();
      onGoal(data.goalId);
    } else if (data.type === 'loopx:ack' && pending && data.requestId === pending.id) cancel();
  };
  win.addEventListener('message', receive);
  return {
    ready(goalId: string | null) {
      if (goalId !== selected) cancel();
      selected = validGoal(goalId) ? goalId : null;
      if (goalId === null || selected) send({ type: 'loopx:ready', mode: 'plugin', goalId });
    },
    openFile(path: string, goalId = selected) {
      return (goalId === null || validGoal(goalId)) && pluginFilePath(path) && send({ type: 'loopx:open-file', goalId, path });
    },
    discuss(goalId: string, taskId: string | undefined, fallback: () => void) {
      cancel();
      if (!validGoal(goalId) || (taskId !== undefined && !text(taskId, 256))) return;
      const id = crypto.randomUUID?.() ?? crypto.getRandomValues(new Uint32Array(4)).join('-');
      pending = { id, timer: win.setTimeout(() => { pending = undefined; fallback(); }, 600) };
      if (!send({ type: 'loopx:discuss-item', requestId: id, goalId, ...(taskId && { taskId }) })) {
        cancel();
        fallback();
      }
    },
    dispose() { cancel(); win.removeEventListener('message', receive); },
  };
}

const cwdKey = ({ host }: PluginEmbedContext) => 'loopx.embed.cwd.' + (host ?? 'plugin');

export function usePluginEmbed() {
  const [context, setContext] = useState(() => {
    const initial = detectPluginEmbed(typeof window === 'undefined' ? { search: '' } : signals(window));
    if (initial.active && !initial.cwd) {
      try {
        const saved = window.sessionStorage.getItem(cwdKey(initial));
        if (directory(saved)) initial.cwd = saved;
      } catch { /* Storage is optional in third-party frames. */ }
    }
    return initial;
  });
  const bridge = useRef<ReturnType<typeof createPluginBridge>>();
  useEffect(() => {
    if (!context.active) return;
    try {
      if (context.cwd) window.sessionStorage.setItem(cwdKey(context), context.cwd);
    } catch { /* Keep the in-memory value. */ }
    const url = new URL(window.location.href);
    if (url.searchParams.has('cwd')) {
      url.searchParams.delete('cwd');
      try { window.history.replaceState(window.history.state, '', url); } catch { /* Opaque webview URL. */ }
    }
  }, [context]);
  return {
    ...context, bridge,
    setCwd: (cwd: string) => setContext(value => ({ ...value, cwd })),
    exit() {
      const url = new URL(window.location.href);
      try { window.sessionStorage.removeItem(cwdKey(context)); } catch { /* Storage may be blocked. */ }
      for (const key of ['surface', 'host', 'cwd']) url.searchParams.delete(key);
      url.searchParams.set('embed', 'full');
      try { window.history.replaceState(window.history.state, '', url); } catch { /* Opaque webview URL. */ }
      setContext(detectPluginEmbed({ search: url.search }));
    },
  };
}
