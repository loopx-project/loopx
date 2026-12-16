const SYSTEM_ROOT_SEGMENTS = new Set([
  'data',
  'home',
  'users',
  'private',
  'var',
  'tmp',
  'opt',
  'srv',
  'etc',
  'usr',
  'mnt',
  'volumes',
  'root',
]);

const USER_HOME_PARENT_SEGMENTS = new Set(['home', 'users']);

/**
 * Formats a workspace/scope path as a compact human-readable folder tail (e.g. `apps/workbench`
 * or `demo-repo`) without leaking raw absolute prefixes such as `/data00/...` or `/home/<user>/...`.
 */
export function formatScopeFolderTail(rawPath: string | null | undefined): string {
  if (!rawPath) return '';
  const trimmed = rawPath.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return '';
  const isAbsolute = trimmed.startsWith('/') || /^[A-Za-z]:[\\/]/.test(trimmed);
  const parts = trimmed.split(/[\\/]+/).filter(Boolean);
  if (!parts.length) return '';
  if (!isAbsolute) {
    return parts.slice(-2).join('/');
  }
  let idx = 0;
  if (/^[A-Za-z]:$/.test(parts[0]!)) idx = 1;
  while (idx < parts.length) {
    const seg = parts[idx]!.toLowerCase();
    if (/^data\d*$/.test(seg) || SYSTEM_ROOT_SEGMENTS.has(seg)) {
      idx += 1;
      if (USER_HOME_PARENT_SEGMENTS.has(seg) && idx < parts.length) {
        idx += 1;
      }
      continue;
    }
    break;
  }
  const meaningful = parts.slice(idx);
  if (meaningful.length > 0) {
    return meaningful.slice(-2).join('/');
  }
  const last = parts.at(-1) ?? '';
  return /^data\d*$/i.test(last) ? '' : last;
}

const RAW_ABS_PATH_RE =
  /(?:^|(?<=[\s`'":：(\[（【,，;；=]))(?:\/(?:data\d*|home|users|var|tmp|srv|opt|etc|usr|private|mnt|volumes|workspaces?)(?:\/[^\s`'"),，;；。！？?!\]）】]+)*|[A-Za-z]:\\[^\s`'"),，;；。！？?!\]）】]+)/gi;

/**
 * Replaces raw absolute machine paths (`/data00/...`, `/home/...`, `/Users/...`, `C:\...`)
 * inside UI display text with safe short folder tails.
 */
export function redactRawPathsInText(raw: string): string {
  if (!raw) return '';
  return raw.replace(RAW_ABS_PATH_RE, (match) => formatScopeFolderTail(match));
}
