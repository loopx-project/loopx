import { execFile } from 'node:child_process';
import { existsSync, realpathSync } from 'node:fs';
import { constants, open, lstat } from 'node:fs/promises';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { HttpError } from './errors.js';

export interface GitFile { path: string; originalPath?: string; index: string; worktree: string }
export interface GitWorktree {
  path: string;
  name: string;
  relPath: string;
  branch: string | null;
  head: string | null;
  main: boolean;
  dirtyCount: number;
  baseBranch: string | null;
  aheadOfBase: number | null;
}
export interface GitBranchFile {
  path: string;
  status: string;
  added: number;
  removed: number;
  binary?: boolean;
  untracked?: boolean;
}
export interface GitBranchDiff {
  baseRef: string | null;
  mergeBase: string | null;
  head: string | null;
  files: GitBranchFile[];
  added: number;
  removed: number;
  truncated: boolean;
}
export interface GitStatus {
  isRepo: boolean; root: string | null; branch: string | null; head: string | null;
  upstream: string | null; ahead: number | null; behind: number | null;
  files: GitFile[]; operation: boolean; agentBusy: boolean; fetchedAt: string | null;
}
export interface GitCommit { hash: string; subject: string; author: string; date: string }
export interface GitLog { head: string | null; commits: GitCommit[]; more: boolean }
export interface GitCommitFiles { files: GitFile[] }
export interface GitDiff { text: string; truncated: boolean; binary: boolean; untracked: boolean }
export interface GitOperation { operation: 'fetch' | 'pull'; changed: boolean | null; status: GitStatus | null; statusError: boolean }
export interface GitDiffOptions {
  staged?: boolean;
  commit?: string | null;
  base?: string | null;
  fromRef?: string | null;
  toRef?: string | null;
  worktree?: string | null;
}
const MAX_OUTPUT = 4 * 1024 * 1024;
const MAX_DIFF = 512 * 1024;
const MAX_DIFF_LINES = 4000;
const MAX_WORKTREES = 32;
const MAX_BRANCH_FILES = 300;
const DEFAULT_BASE_REFS = ['origin/main', 'main', 'origin/master', 'master'] as const;
const PAGE = 30;
const fail = (code: string, status = 409): never => { throw new HttpError(status, `Git: ${code}`, { gitCode: code }); };
const within = (root: string, path: string) => path === root || path.startsWith(root + sep);

/** A small file made of empty lines must not turn into hundreds of thousands of DOM rows. */
function capDiff(text: string, truncated: boolean): { text: string; truncated: boolean } {
  let end = -1;
  for (let line = 0; line < MAX_DIFF_LINES; line++) {
    end = text.indexOf('\n', end + 1);
    if (end === -1) return { text, truncated };
  }
  return end + 1 < text.length ? { text: text.slice(0, end + 1), truncated: true } : { text, truncated };
}

/** Synchronous identity for the turn-start guard; separate worktrees have separate roots. */
export function gitWorktreeRoot(cwd: string): string | null {
  let dir: string;
  try { dir = realpathSync(cwd); } catch { return null; }
  const ceilings = new Set(
    (process.env.GIT_CEILING_DIRECTORIES ?? '')
      .split(process.platform === 'win32' ? ';' : ':')
      .filter(Boolean)
      .map(entry => { try { return realpathSync(entry); } catch { return resolve(entry); } }),
  );
  for (;;) {
    if (existsSync(join(dir, '.git'))) return dir;
    const parent = dirname(dir);
    if (parent === dir || ceilings.has(parent)) return null;
    dir = parent;
  }
}

/** No shell, credential prompts, optional index writes, external diff drivers, or hooks. */
function git(cwd: string, args: string[], opts: { network?: boolean; diff?: boolean } = {}): Promise<{ text: string; truncated: boolean }> {
  const env = { ...process.env, LC_ALL: 'C', GIT_OPTIONAL_LOCKS: '0', GIT_TERMINAL_PROMPT: '0', GIT_ASKPASS: '/bin/false', SSH_ASKPASS: '/bin/false', GCM_INTERACTIVE: 'never' };
  for (const key of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR']) delete env[key as keyof typeof env];
  return new Promise((resolveResult, reject) => {
    const child = execFile('git', ['--literal-pathspecs', '--no-pager', '-C', cwd, '-c', 'core.quotepath=false', '-c', 'core.hooksPath=/dev/null', ...args], {
      env, encoding: 'utf8', timeout: opts.network ? 60_000 : 15_000, maxBuffer: opts.diff ? MAX_DIFF : MAX_OUTPUT,
    }, (error, stdout, stderr) => {
      const overflow = error && (error as NodeJS.ErrnoException).code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER';
      if (overflow && opts.diff) {
        const end = stdout.lastIndexOf('\n');
        return resolveResult({ text: end >= 0 ? stdout.slice(0, end + 1) : '', truncated: true });
      }
      if (error) {
        // Git's stderr may contain a credential-bearing remote URL. Only stable codes leave here.
        const code = overflow ? 'too_large' : (error as { killed?: boolean }).killed ? 'timeout' : /fast-forward|diverg/i.test(stderr) ? 'diverged' : 'command_failed';
        reject(new HttpError(422, `Git: ${code}`, { gitCode: code }));
      } else resolveResult({ text: stdout, truncated: false });
    });
    child.stdin?.end();
  });
}

function statusFiles(text: string): GitFile[] {
  const parts = text.split('\0'), out: GitFile[] = [];
  for (let i = 0; i < parts.length; i++) {
    const row = parts[i];
    if (row.startsWith('? ')) { out.push({ path: row.slice(2), index: '?', worktree: '?' }); continue; }
    const match = row.match(/^1 (\S{2}) (?:\S+ ){6}([\s\S]+)$/)
      ?? row.match(/^2 (\S{2}) (?:\S+ ){7}([\s\S]+)$/)
      ?? row.match(/^u (\S{2}) (?:\S+ ){8}([\s\S]+)$/);
    if (!match) continue;
    const file: GitFile = { path: match[2], index: match[1][0].replace('.', ' '), worktree: match[1][1].replace('.', ' ') };
    if (row.startsWith('2 ')) file.originalPath = parts[++i];
    out.push(file);
  }
  return out;
}

/** Git data belongs to a thread's checkout, never to an agent adapter or its session. */
export class GitManager {
  private readonly locks = new Set<string>();
  private readonly pulling = new Set<string>();
  private readonly fetched = new Map<string, string>();
  constructor(private readonly cwd: (id: string) => string, private readonly authorize: (id: string, path: string) => void, private readonly agentBusy: (root: string) => boolean) {}

  assertTurnAllowed(cwd: string): void {
    if (!this.pulling.size) return;
    const root = gitWorktreeRoot(cwd);
    if (root && this.pulling.has(root)) fail('busy');
  }

  private async repoForDir(cwd: string, authorize: (path: string) => void): Promise<{ root: string; common: string } | null> {
    const root = gitWorktreeRoot(cwd);
    if (!root) return null;
    authorize(root);
    // Validate the actual Git root as well; a corrupt .git is a failure, not an empty repository.
    const actual = (await git(cwd, ['rev-parse', '--show-toplevel'])).text.trim();
    if (realpathSync(actual) !== root) fail('invalid_repo', 422);
    const common = realpathSync(resolve(root, (await git(root, ['rev-parse', '--git-common-dir'])).text.trim()));
    return { root, common };
  }

  private async repo(id: string): Promise<{ root: string; common: string } | null> {
    return this.repoForDir(this.cwd(id), (path) => this.authorize(id, path));
  }

  private async defaultBaseRef(root: string): Promise<string | null> {
    for (const candidate of DEFAULT_BASE_REFS) {
      try {
        await git(root, ['rev-parse', '--verify', '--quiet', `${candidate}^{commit}`]);
        return candidate;
      } catch {
        // try next base candidate
      }
    }
    return null;
  }

  private async parseWorktrees(repoRoot: string, authorize: (path: string) => void): Promise<GitWorktree[]> {
    const out = (await git(repoRoot, ['worktree', 'list', '--porcelain'])).text;
    const rawEntries: Array<Record<string, string>> = [];
    let current: Record<string, string> = {};
    for (const line of out.split('\n')) {
      const trimmed = line.trim();
      if (!trimmed) {
        if (current.worktree) rawEntries.push(current);
        current = {};
        continue;
      }
      const sp = trimmed.indexOf(' ');
      if (sp >= 0) current[trimmed.slice(0, sp)] = trimmed.slice(sp + 1).trim();
      else current[trimmed] = '1';
    }
    if (current.worktree) rawEntries.push(current);

    const mainRoot = rawEntries[0]?.worktree && existsSync(rawEntries[0].worktree)
      ? realpathSync(rawEntries[0].worktree)
      : repoRoot;
    const baseBranch = await this.defaultBaseRef(repoRoot);
    const list: GitWorktree[] = [];

    for (let i = 0; i < rawEntries.length && list.length < MAX_WORKTREES; i++) {
      const entry = rawEntries[i]!;
      if (entry.bare === '1' || entry.prunable || !entry.worktree || !existsSync(entry.worktree)) continue;
      let resolved: string;
      try { resolved = realpathSync(entry.worktree); } catch { continue; }
      try { authorize(resolved); } catch { continue; }
      const rawBranch = entry.branch ?? '';
      const branch = rawBranch.startsWith('refs/heads/') ? rawBranch.slice('refs/heads/'.length) : (rawBranch || null);
      const head = entry.HEAD && /^[a-f0-9]{40,64}$/.test(entry.HEAD) ? entry.HEAD : null;
      let dirtyCount = 0;
      try {
        // A rename carries its original path as a second field, so count entries rather than fields.
        dirtyCount = statusFiles((await git(resolved, ['status', '--porcelain=v2', '-z'])).text).length;
      } catch {
        dirtyCount = 0;
      }
      let aheadOfBase: number | null = null;
      if (baseBranch && head) {
        try {
          const cnt = (await git(resolved, ['rev-list', '--count', `${baseBranch}..HEAD`])).text.trim();
          const parsed = Number(cnt);
          if (Number.isFinite(parsed)) aheadOfBase = parsed;
        } catch {
          aheadOfBase = null;
        }
      }
      const rel = relative(mainRoot, resolved);
      const relPath = !rel || rel === '.' ? '' : (!rel.startsWith('..') && !isAbsolute(rel) ? rel.replaceAll('\\', '/') : resolved);
      const name = resolved.split(/[\\/]/).filter(Boolean).pop() || resolved;
      list.push({
        path: resolved,
        name,
        relPath,
        branch,
        head,
        main: resolved === mainRoot,
        dirtyCount,
        baseBranch,
        aheadOfBase,
      });
    }
    return list;
  }

  private async resolveWorktreeDir(baseCwd: string, authorize: (path: string) => void, worktree?: string | null): Promise<string> {
    if (!worktree || !worktree.trim()) return baseCwd;
    const wanted = worktree.trim();
    const repo = await this.repoForDir(baseCwd, authorize);
    if (!repo) fail('not_repo');
    const all = await this.parseWorktrees(repo!.root, authorize);
    let hit = all.find((w) => w.path === wanted || (w.relPath && w.relPath === wanted) || (wanted === '.' && w.main));
    if (!hit) {
      // Core emits directory basenames for linked worktrees located outside the main checkout.
      const byName = all.filter((w) => w.name === wanted);
      if (byName.length === 1) hit = byName[0];
    }
    if (!hit) fail('invalid_path', 403);
    return hit!.path;
  }

  async worktreesForDir(cwd: string, authorize: (path: string) => void): Promise<GitWorktree[]> {
    const repo = await this.repoForDir(cwd, authorize);
    if (!repo) return [];
    return this.parseWorktrees(repo.root, authorize);
  }

  async worktrees(id: string): Promise<GitWorktree[]> {
    return this.worktreesForDir(this.cwd(id), (path) => this.authorize(id, path));
  }

  async statusForDir(baseCwd: string, authorize: (path: string) => void, worktree?: string | null): Promise<GitStatus> {
    const cwd = worktree ? await this.resolveWorktreeDir(baseCwd, authorize, worktree) : baseCwd;
    const repo = await this.repoForDir(cwd, authorize);
    const empty: GitStatus = { isRepo: false, root: null, branch: null, head: null, upstream: null, ahead: null, behind: null, files: [], operation: false, agentBusy: false, fetchedAt: null };
    if (!repo) return empty;
    const { root, common } = repo;
    const result = await git(root, ['status', '--porcelain=v2', '--branch', '-z', '--untracked-files=all']);
    const headers = new Map<string, string>();
    for (const line of result.text.split('\0')) if (line.startsWith('# ')) {
      const split = line.indexOf(' ', 2); headers.set(line.slice(2, split), line.slice(split + 1));
    }
    const ab = headers.get('branch.ab')?.match(/^\+(\d+) -(\d+)$/);
    const files = statusFiles(result.text);
    const branch = headers.get('branch.head'), head = headers.get('branch.oid');
    const gitDir = resolve(root, (await git(root, ['rev-parse', '--git-dir'])).text.trim());
    return { ...empty, isRepo: true, root, branch: branch === '(detached)' ? null : branch ?? null,
      head: head === '(initial)' ? null : head ?? null, upstream: headers.get('branch.upstream') ?? null,
      ahead: ab ? Number(ab[1]) : null, behind: ab ? Number(ab[2]) : null, files,
      operation: ['MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer'].some(name => existsSync(join(gitDir, name))),
      agentBusy: this.agentBusy(root), fetchedAt: this.fetched.get(common) ?? null };
  }

  async status(id: string, worktree?: string | null): Promise<GitStatus> {
    return this.statusForDir(this.cwd(id), (path) => this.authorize(id, path), worktree);
  }

  private async requireRepoForDir(baseCwd: string, authorize: (path: string) => void, worktree?: string | null) {
    const cwd = worktree ? await this.resolveWorktreeDir(baseCwd, authorize, worktree) : baseCwd;
    const repo = await this.repoForDir(cwd, authorize);
    if (!repo) return fail('not_repo');
    return repo;
  }

  async branchDiffForDir(baseCwd: string, authorize: (path: string) => void, worktree?: string | null, requestedBase?: string | null): Promise<GitBranchDiff> {
    const { root } = await this.requireRepoForDir(baseCwd, authorize, worktree);
    const status = await this.statusForDir(root, authorize);
    const head = status.head;
    const baseRef = requestedBase && /^[\w./-]{1,120}$/.test(requestedBase) && !requestedBase.startsWith('-')
      ? requestedBase
      : await this.defaultBaseRef(root);
    if (!head || !baseRef) {
      return { baseRef, mergeBase: null, head, files: [], added: 0, removed: 0, truncated: false };
    }
    let mergeBase: string;
    try {
      mergeBase = (await git(root, ['merge-base', baseRef, head])).text.trim();
    } catch {
      return { baseRef, mergeBase: null, head, files: [], added: 0, removed: 0, truncated: false };
    }
    if (!/^[a-f0-9]{40,64}$/.test(mergeBase)) {
      return { baseRef, mergeBase: null, head, files: [], added: 0, removed: 0, truncated: false };
    }

    const [numstatOut, nameStatusOut] = await Promise.all([
      git(root, ['diff', '--numstat', '--no-renames', '-z', mergeBase, '--']),
      git(root, ['diff', '--name-status', '--no-renames', '-z', mergeBase, '--']),
    ]);
    const statusByPath = new Map<string, string>();
    const nsParts = nameStatusOut.text.split('\0');
    for (let i = 0; i + 1 < nsParts.length; i += 2) {
      const code = nsParts[i]?.trim();
      const fpath = nsParts[i + 1];
      if (code && fpath) statusByPath.set(fpath, code[0]!);
    }

    const files: GitBranchFile[] = [];
    const seen = new Set<string>();
    for (const row of numstatOut.text.split('\0')) {
      if (!row) continue;
      const cols = row.split('\t');
      if (cols.length < 3) continue;
      const rawAdd = cols[0]!;
      const rawDel = cols[1]!;
      const fpath = cols.slice(2).join('\t');
      if (!fpath) continue;
      seen.add(fpath);
      const binary = rawAdd === '-' || rawDel === '-';
      files.push({
        path: fpath,
        status: statusByPath.get(fpath) ?? 'M',
        added: binary ? 0 : Number(rawAdd) || 0,
        removed: binary ? 0 : Number(rawDel) || 0,
        ...(binary ? { binary: true } : {}),
      });
    }

    for (const f of status.files) {
      if (f.index !== '?' || seen.has(f.path)) continue;
      let added = 0;
      let binary = false;
      try {
        const full = this.path(root, f.path);
        const st = await lstat(full);
        if (st.isFile()) {
          const handle = await open(full, constants.O_RDONLY | constants.O_NOFOLLOW);
          try {
            const buf = Buffer.alloc(Math.min(st.size, MAX_DIFF));
            const { bytesRead } = await handle.read(buf, 0, buf.length, 0);
            binary = buf.subarray(0, Math.min(bytesRead, 8192)).includes(0);
            if (!binary && bytesRead > 0) {
              const text = buf.subarray(0, bytesRead).toString('utf8');
              added = text.split('\n').length - (text.endsWith('\n') ? 1 : 0);
            }
          } finally { await handle.close(); }
        }
      } catch { /* skip unreadable untracked file stats */ }
      files.push({ path: f.path, status: '?', added, removed: 0, ...(binary ? { binary: true } : {}), untracked: true });
    }

    const totalAdded = files.reduce((n, f) => n + f.added, 0);
    const totalRemoved = files.reduce((n, f) => n + f.removed, 0);
    const truncated = files.length > MAX_BRANCH_FILES;
    return {
      baseRef,
      mergeBase,
      head,
      files: files.slice(0, MAX_BRANCH_FILES),
      added: totalAdded,
      removed: totalRemoved,
      truncated,
    };
  }

  async branchDiff(id: string, worktree?: string | null, baseRef?: string | null): Promise<GitBranchDiff> {
    return this.branchDiffForDir(this.cwd(id), (path) => this.authorize(id, path), worktree, baseRef);
  }

  private path(root: string, raw: unknown): string {
    if (typeof raw !== 'string' || !raw || raw.length > 4096 || raw.includes('\0') || isAbsolute(raw) || raw.split(/[\\/]/).some(p => p === '..' || p.toLowerCase() === '.git')) return fail('invalid_path', 400);
    const full = resolve(root, raw);
    if (!within(root, full) || relative(root, full) !== raw) return fail('invalid_path', 400);
    // Check the nearest existing ancestor too, including deleted historical paths and symlinks.
    let current = full;
    while (!existsSync(current) && current !== root) current = dirname(current);
    if (!within(root, realpathSync(current))) return fail('invalid_path', 403);
    return full;
  }

  private hash(raw: unknown): string {
    if (typeof raw !== 'string' || !/^[a-f0-9]{40,64}$/.test(raw)) return fail('invalid_commit', 400);
    return raw;
  }

  async logForDir(baseCwd: string, authorize: (path: string) => void, head?: string | null, skip = 0, worktree?: string | null): Promise<GitLog> {
    const { root } = await this.requireRepoForDir(baseCwd, authorize, worktree);
    if (!Number.isSafeInteger(skip) || skip < 0 || skip > 100_000) return fail('invalid_page', 400);
    const at = head ? this.hash(head) : (await this.statusForDir(root, authorize)).head;
    if (!at) return { head: null, commits: [], more: false };
    const fields = (await git(root, ['log', at, `--skip=${skip}`, `--max-count=${PAGE + 1}`, '--format=%H%x00%an%x00%aI%x00%s%x00', '--'])).text.split('\0');
    const commits: GitCommit[] = [];
    for (let i = 0; i + 3 < fields.length; i += 4) commits.push({ hash: fields[i].trim(), author: fields[i + 1], date: fields[i + 2], subject: fields[i + 3] });
    return { head: at, commits: commits.slice(0, PAGE), more: commits.length > PAGE };
  }

  async log(id: string, head?: string | null, skip = 0, worktree?: string | null): Promise<GitLog> {
    return this.logForDir(this.cwd(id), (path) => this.authorize(id, path), head, skip, worktree);
  }

  private async commitBase(root: string, commit: string): Promise<string | null> {
    const parents = (await git(root, ['show', '-s', '--format=%P', this.hash(commit), '--'])).text.trim();
    return parents.split(' ')[0] || null;
  }

  async commitFilesForDir(baseCwd: string, authorize: (path: string) => void, commit: string, worktree?: string | null): Promise<GitCommitFiles> {
    const { root } = await this.requireRepoForDir(baseCwd, authorize, worktree);
    const parent = await this.commitBase(root, commit);
    const args = parent ? ['diff', parent, commit] : ['diff-tree', '--root', '--no-commit-id', '-r', commit];
    const fields = (await git(root, [...args, '--name-status', '--no-renames', '-z', '--'])).text.split('\0');
    const files: GitFile[] = [];
    for (let i = 0; i + 1 < fields.length; i += 2) files.push({ path: fields[i + 1], index: fields[i], worktree: ' ' });
    return { files };
  }

  async commitFiles(id: string, commit: string, worktree?: string | null): Promise<GitCommitFiles> {
    return this.commitFilesForDir(this.cwd(id), (path) => this.authorize(id, path), commit, worktree);
  }

  private async readUntrackedFile(full: string): Promise<GitDiff> {
    const stat = await lstat(full);
    if (!stat.isFile()) return fail('unsupported_file', 422);
    const handle = await open(full, constants.O_RDONLY | constants.O_NOFOLLOW);
    try {
      const buffer = Buffer.alloc(MAX_DIFF + 1);
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
      const binary = buffer.subarray(0, Math.min(bytesRead, 8192)).includes(0);
      let text = binary ? '' : buffer.subarray(0, Math.min(bytesRead, MAX_DIFF)).toString('utf8');
      if (bytesRead > MAX_DIFF) text = text.slice(0, Math.max(0, text.lastIndexOf('\n') + 1));
      return { ...capDiff(text, bytesRead > MAX_DIFF), binary, untracked: true };
    } finally { await handle.close(); }
  }

  async diffForDir(baseCwd: string, authorize: (path: string) => void, raw: unknown, opts: GitDiffOptions = {}): Promise<GitDiff> {
    const { root } = await this.requireRepoForDir(baseCwd, authorize, opts.worktree);
    const full = this.path(root, raw), path = raw as string;
    let args: string[];
    const paths = [path];
    if (opts.fromRef && opts.toRef) {
      const fromHash = this.hash(opts.fromRef);
      const toHash = this.hash(opts.toRef);
      try {
        const out = await git(root, ['diff', fromHash, toHash, '--no-ext-diff', '--no-textconv', '--no-renames', '--no-color', '--', path], { diff: true });
        return { ...capDiff(out.text, out.truncated), binary: /^Binary files .* differ$/m.test(out.text) || /^GIT binary patch$/m.test(out.text), untracked: false };
      } catch {
        return fail('snapshot_unavailable', 404);
      }
    }
    if (opts.base) {
      const baseHash = this.hash(opts.base);
      const status = await this.statusForDir(root, authorize);
      const untracked = status.files.find(f => f.path === path && f.index === '?' && f.worktree === '?');
      if (untracked) return this.readUntrackedFile(full);
      args = ['diff', baseHash];
    } else if (opts.commit) {
      const files = await this.commitFilesForDir(root, authorize, this.hash(opts.commit));
      if (!files.files.some(f => f.path === path)) return fail('file_changed', 404);
      const parent = await this.commitBase(root, opts.commit);
      args = parent ? ['diff', parent, opts.commit] : ['show', '--format=', '--root', opts.commit];
    } else {
      const status = await this.statusForDir(root, authorize), file = status.files.find(f => f.path === path);
      if (!file) return fail('file_changed', 404);
      if (file.index === '?' && file.worktree === '?') {
        if (opts.staged) return fail('file_changed', 404);
        return this.readUntrackedFile(full);
      }
      if (file.originalPath) { this.path(root, file.originalPath); paths.push(file.originalPath); }
      args = ['diff', ...(opts.staged ? ['--cached'] : [])];
    }
    const out = await git(root, [...args, '--no-ext-diff', '--no-textconv', '--no-renames', '--no-color', '--', ...paths], { diff: true });
    return { ...capDiff(out.text, out.truncated), binary: /^Binary files .* differ$/m.test(out.text) || /^GIT binary patch$/m.test(out.text), untracked: false };
  }

  async diff(id: string, raw: unknown, staged = false, commit?: string | null, opts: Omit<GitDiffOptions, 'staged' | 'commit'> = {}): Promise<GitDiff> {
    return this.diffForDir(this.cwd(id), (path) => this.authorize(id, path), raw, { staged, commit, ...opts });
  }

  async operateForDir(
    baseCwd: string,
    authorize: (path: string) => void,
    operation: 'fetch' | 'pull',
    worktree?: string | null,
    readStatus?: () => Promise<GitStatus>,
  ): Promise<GitOperation> {
    const { root, common } = await this.requireRepoForDir(baseCwd, authorize, worktree);
    const getStatus = readStatus ?? (() => this.statusForDir(root, authorize));
    if (this.locks.has(common)) return fail('busy');
    this.locks.add(common);
    if (operation === 'pull') this.pulling.add(root);
    try {
      let before: GitStatus | null = null;
      if (operation === 'pull') {
        before = await getStatus();
        if (this.agentBusy(root)) return fail('agent_busy');
        if (before.operation) return fail('operation_in_progress');
        if (!before.branch) return fail('detached');
        if (!before.upstream) return fail('no_upstream');
        if (before.files.length) return fail('dirty');
        if ((before.ahead ?? 0) > 0 && (before.behind ?? 0) > 0) return fail('diverged');
        await git(root, ['-c', 'pull.rebase=false', '-c', 'merge.autoStash=false', '-c', 'rebase.autoStash=false', 'pull', '--ff-only', '--no-rebase', '--no-autostash', '--no-recurse-submodules'], { network: true });
      } else {
        const remotes = (await git(root, ['remote'])).text.trim();
        if (!remotes) return fail('no_remote');
        await git(root, ['fetch', '--all', '--no-recurse-submodules'], { network: true });
      }
      this.fetched.set(common, new Date().toISOString());
      // A successful mutation is never reported as failed merely because the following read failed.
      try {
        const status = await getStatus();
        return { operation, changed: operation === 'pull' && before?.head !== status.head, status, statusError: false };
      } catch { return { operation, changed: null, status: null, statusError: true }; }
    } finally { this.locks.delete(common); this.pulling.delete(root); }
  }

  async operate(id: string, operation: 'fetch' | 'pull', worktree?: string | null): Promise<GitOperation> {
    return this.operateForDir(this.cwd(id), (path) => this.authorize(id, path), operation, worktree, () => this.status(id, worktree));
  }
}
