import { lstat, readdir } from 'node:fs/promises';
import { realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, delimiter, dirname, join, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

/** Server dependencies are not implicitly installed user agents (OAR bundles a Pi SDK). */
export function isWorkbenchDependency(command: string): boolean {
  try {
    const file = realpathSync(command);
    const app = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..');
    return [join(app, 'node_modules'), join(app, 'packages/daemon/node_modules')].some(directory => {
      try { return file.startsWith(realpathSync(directory) + sep); } catch { return false; }
    });
  } catch { return false; }
}

/** Resolve only a known directory setting; never include arbitrary instance environment in a handover. */
export function configDirectory(env: Record<string, string>, key: string | readonly string[], fallback: string[], cwd: string): string {
  const keys = typeof key === 'string' ? [key] : key;
  const value = keys.map((k) => env[k]).find(Boolean) ?? keys.map((k) => process.env[k]).find(Boolean);
  return value ? resolve(cwd, value) : resolve(env.HOME ?? process.env.HOME ?? homedir(), ...fallback);
}

/**
 * Candidate Codex homes in Core's discovery order (`LOOPX_CODEX_HOMES`, otherwise
 * an explicit `CODEX_HOME`, otherwise `~/.codex` plus sorted `~/.codex-*` sibling homes).
 */
export async function codexCandidateHomes(env: Record<string, string>, cwd: string): Promise<string[]> {
  const explicitList = env.LOOPX_CODEX_HOMES ?? process.env.LOOPX_CODEX_HOMES;
  if (explicitList !== undefined) {
    const seen = new Set<string>();
    for (const part of explicitList.split(delimiter)) {
      const trimmed = part.trim();
      if (trimmed) seen.add(resolve(cwd, trimmed));
    }
    return [...seen];
  }
  const primary = configDirectory(env, 'CODEX_HOME', ['.codex'], cwd);
  if (env.CODEX_HOME || process.env.CODEX_HOME) return [primary];
  const userHome = resolve(env.HOME ?? process.env.HOME ?? homedir());
  const homes = [primary];
  try {
    const entries = await readdir(userHome, { withFileTypes: true });
    const siblings = entries
      .filter((entry) => entry.isDirectory() && entry.name.startsWith('.codex-') && entry.name.length > '.codex-'.length)
      .map((entry) => join(userHome, entry.name))
      .sort();
    for (const candidate of siblings) {
      if (!homes.includes(candidate)) homes.push(candidate);
    }
  } catch {
    // Keep the primary home when listing the parent directory fails.
  }
  return homes;
}

export function quoteArg(value: string): string {
  return `'${value.replace(/'/g, `'\\''`)}'`;
}

export interface SessionFileLookup {
  path: string | null;
  truncated: boolean;
  rejectedSymlink: boolean;
}

const MAX_SESSION_FILE_CACHE = 512;
const MAX_SESSION_SCAN_ENTRIES = 200_000;
const sessionFileCache = new Map<string, string>();

export function clearSessionFileCache(): void {
  sessionFileCache.clear();
}

/**
 * Search only the adapter's session tree, without following symlinks or reading transcript bodies.
 * Traverses subdirectories newest-first (descending name order, matching YYYY/MM/DD trees) and
 * checks files ascending so uncompressed `.jsonl` wins over `.jsonl.zst` when both exist.
 */
export async function findSessionFileWithStatus(
  root: string,
  id: string | null,
  depth: number,
  matches: (name: string, id: string) => boolean,
  maxEntries = MAX_SESSION_SCAN_ENTRIES,
): Promise<SessionFileLookup> {
  if (!id || !/^[a-z0-9_-]+$/i.test(id)) {
    return { path: null, truncated: false, rejectedSymlink: false };
  }
  const cacheKey = `${root}\0${depth}\0${id}`;
  const cached = sessionFileCache.get(cacheKey);
  if (cached && matches(basename(cached), id)) {
    try {
      const st = await lstat(cached);
      if (st.isFile()) {
        sessionFileCache.delete(cacheKey);
        sessionFileCache.set(cacheKey, cached);
        return { path: cached, truncated: false, rejectedSymlink: false };
      }
    } catch {
      // Moved or deleted; fall through to fresh scan.
    }
    sessionFileCache.delete(cacheKey);
  }

  let remaining = maxEntries;
  let truncated = false;
  let rejectedSymlink = false;
  const visit = async (dir: string, levels: number): Promise<string | null> => {
    let entries;
    try {
      entries = await readdir(dir, { withFileTypes: true });
    } catch (err) {
      const code = (err as NodeJS.ErrnoException | null)?.code;
      if (code !== 'ENOENT' && code !== 'ENOTDIR') truncated = true;
      return null;
    }
    const files: typeof entries = [];
    const dirs: typeof entries = [];
    for (const entry of entries) {
      if (entry.isFile() || entry.isSymbolicLink()) files.push(entry);
      else if (levels > 0 && entry.isDirectory()) dirs.push(entry);
    }
    if (files.length > 1) {
      files.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    }
    for (const entry of files) {
      if (--remaining < 0) {
        truncated = true;
        return null;
      }
      if (!matches(entry.name, id)) continue;
      if (entry.isSymbolicLink()) {
        rejectedSymlink = true;
        continue;
      }
      return join(dir, entry.name);
    }
    if (dirs.length > 1) {
      dirs.sort((a, b) => (a.name < b.name ? 1 : a.name > b.name ? -1 : 0));
    }
    for (const entry of dirs) {
      if (--remaining < 0) {
        truncated = true;
        return null;
      }
      const found = await visit(join(dir, entry.name), levels - 1);
      if (found) return found;
      if (truncated) return null;
    }
    return null;
  };

  const found = await visit(root, depth);
  if (found) {
    sessionFileCache.delete(cacheKey);
    sessionFileCache.set(cacheKey, found);
    while (sessionFileCache.size > MAX_SESSION_FILE_CACHE) {
      sessionFileCache.delete(sessionFileCache.keys().next().value!);
    }
  }
  return { path: found, truncated, rejectedSymlink };
}

/** Search only the adapter's session tree, without following symlinks or reading transcript bodies. */
export async function findSessionFile(
  root: string,
  id: string | null,
  depth: number,
  matches: (name: string, id: string) => boolean,
): Promise<string | null> {
  return (await findSessionFileWithStatus(root, id, depth, matches)).path;
}
