import { t } from './i18n';
/** Last path segment, for showing a project name without the full path. */
export function folderName(path: string): string {
  const parts = path.split('/').filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

/** One step of a picker's breadcrumb trail. `home` marks the home-directory step. */
export interface NavCrumb {
  name: string;
  path: string;
  home?: boolean;
}

/**
 * The clickable trail above a folder list: from the home directory (the usual top) or the
 * filesystem root down to `path`, one step per folder. Deep middles collapse into a single
 * unclickable `…` step, so the trail stays on one line however far down it goes.
 */
export function navCrumbs(path: string, home: string | null): Array<NavCrumb | { dot: true }> {
  const clean = path.replace(/\/+$/, '') || '/';
  const base = home && home !== '/' && (clean === home || clean.startsWith(`${home}/`)) ? home : '/';
  const top: NavCrumb = base === '/' ? { name: '', path: '/' } : { name: '', path: base, home: true };
  const parts = clean === base ? [] : clean.slice(base === '/' ? 1 : base.length + 1).split('/').filter(Boolean);
  const crumbs: NavCrumb[] = parts.map((name, i) => ({
    name,
    path: base === '/' ? `/${parts.slice(0, i + 1).join('/')}` : `${base}/${parts.slice(0, i + 1).join('/')}`,
  }));
  if (crumbs.length <= 3) return [top, ...crumbs];
  return [top, crumbs[0]!, { dot: true }, crumbs[crumbs.length - 2]!, crumbs[crumbs.length - 1]!];
}

const withSlash = (root: string) => (root.endsWith('/') ? root : `${root}/`);

/**
 * A path as shown in the UI: relative to the thread's directory when it is inside it.
 * `roots` holds every spelling of that directory. Agents often report the resolved path,
 * which differs from the one the thread was created with when a symlink is involved.
 */
export function relativePath(path: string, roots: string[]): string {
  for (const root of roots) {
    if (!root || root === '/') continue;
    if (path === root) return '.';
    if (path.startsWith(withSlash(root))) return path.slice(withSlash(root).length);
  }
  return path;
}

/**
 * Removes the thread's directory from free text such as a tool title, so lines stay short.
 * Only at the start of a path: a directory name that merely appears inside a longer path is left alone.
 */
export function shortenPaths(text: string, roots: string[]): string {
  let out = text;
  // Longest first, so a root nested in another is not cut short by the outer one.
  const ordered = [...new Set(roots)].filter((r) => r && r !== '/').sort((a, b) => b.length - a.length);
  for (const root of ordered) {
    const escaped = withSlash(root).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    out = out.replace(new RegExp(`(^|[\\s"'\`(=:,])${escaped}`, 'g'), '$1');
  }
  return out;
}

// The hub stores a message's pictures as <data dir>/attachments/<thread id>/<image id>.<ext>.
const ATTACHMENT_PATH = /(?:\/[^\s"'`]*)?\/attachments\/[0-9a-f-]{36}\/[0-9a-f-]{36}\.(?:png|jpg|gif|webp)/gi;

/** Replaces the paths of pictures the user sent with a name, where an agent mentions them (it opens them by path). */
export function nameAttachments(text: string): string {
  return text.replace(ATTACHMENT_PATH, t('view.sentImage'));
}

/** File names the hub can show as pictures. Whether a file really is one is for the daemon to say. */
export const IMAGE_FILE = /\.(?:png|jpe?g|gif|webp|svg)$/i;

/** HTML pages rendered in the isolated-origin sandbox preview by default. */
export const HTML_FILE = /\.html?$/i;

/** Files that offer an explicit Preview | Source toggle in the preview and file panels. */
export const PREVIEWABLE_FILE = /\.(?:html?|svg)$/i;

/** File names the browser can play itself. Shown with a player rather than as binary. */
export const VIDEO_FILE = /\.(?:mp4|m4v|mov|webm)$/i;

/** PDF reports the browser shows in its own viewer, streamed from a signed link. */
export const PDF_FILE = /\.pdf$/i;

export type LinkTarget =
  /** An address on the web: opens in a tab of its own, so the hub stays where it is. */
  | { kind: 'web'; url: string }
  /** Another thread of this hub, written as `thread://<id>`. The id may be a short prefix; where
   *  the whole thread is found is decided where it is opened, so an archived thread links too. */
  | { kind: 'thread'; id: string }
  /** A dispatched Steward task in this workbench, written as `task://<id>`. */
  | { kind: 'task'; id: string }
  /** A LoopX Goal Todo, written as `todo://<id>` or `todo://<goalId>/<id>`. */
  | { kind: 'todo'; id: string; goalId?: string }
  /** A LoopX Goal, written as `goal://<id>`. */
  | { kind: 'goal'; id: string }
  /** A file on the agent's host. The browser cannot go there; `path` is what the daemon is asked for. */
  | { kind: 'file'; path: string }
  /** A place on this page, such as a footnote. */
  | { kind: 'anchor' }
  /** Nothing that should be followed. */
  | { kind: 'none' };

function decodeLinkPart(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/**
 * Where a link in an answer leads. Agents link the files they wrote, as `file://` addresses or as
 * bare paths; followed like a web link, either would take the browser away from the thread, to a
 * page that is not there.
 */
export function linkTarget(href: string): LinkTarget {
  const raw = href.trim();
  if (!raw) return { kind: 'none' };
  if (raw.startsWith('#')) return { kind: 'anchor' };
  if (/^(?:https?:\/\/|mailto:|tel:)/i.test(raw)) return { kind: 'web', url: raw };
  if (/^thread:\/\//i.test(raw)) {
    // An agent names another conversation like this; an empty or bare-slash rest is not a thread.
    const id = decodeLinkPart(raw.slice('thread://'.length)).replace(/\/+$/, '').trim();
    if (id) return { kind: 'thread', id };
    return { kind: 'none' };
  }
  if (/^task:\/\//i.test(raw)) {
    const id = decodeLinkPart(raw.slice('task://'.length)).replace(/\/+$/, '').trim();
    if (id) return { kind: 'task', id };
    return { kind: 'none' };
  }
  if (/^goal:\/\//i.test(raw)) {
    const id = decodeLinkPart(raw.slice('goal://'.length)).replace(/\/+$/, '').trim();
    if (id) return { kind: 'goal', id };
    return { kind: 'none' };
  }
  if (/^todo:\/\//i.test(raw)) {
    const rest = raw.slice('todo://'.length);
    const [pathPart, queryPart = ''] = rest.split('?');
    const segments = pathPart.split('/').map(s => decodeLinkPart(s).trim()).filter(Boolean);
    const params = new URLSearchParams(queryPart);
    const queryGoalId = params.get('goalId')?.trim() || params.get('goal')?.trim() || undefined;
    if (segments.length >= 2) {
      return { kind: 'todo', goalId: segments[0], id: segments.slice(1).join('/') };
    }
    if (segments.length === 1) {
      return queryGoalId ? { kind: 'todo', id: segments[0]!, goalId: queryGoalId } : { kind: 'todo', id: segments[0]! };
    }
    return { kind: 'none' };
  }
  const isFileUrl = /^file:\/\//i.test(raw);
  // Anything else with a scheme is not ours to follow. `a.ts:12` is a path with a line number, not a scheme.
  if (!isFileUrl && /^(?:[a-z][a-z0-9+.-]*:\/\/|(?:javascript|vbscript|data|blob):)/i.test(raw)) return { kind: 'none' };
  let path = isFileUrl ? raw.slice('file://'.length) : raw;
  path = decodeLinkPart(path);
  return path ? { kind: 'file', path } : { kind: 'none' };
}
