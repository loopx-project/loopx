/**
 * The git layer for L2 proactive sandbox runs (see docs/proactive-design.md). Pure git: this
 * module knows nothing about the store, threads or HTTP — the proactive service wires it.
 *
 * Every matter's sandbox is a worktree of the target repository under `<repo>/.worktrees/`
 * on a branch of its own, `loopx/proactive/<matterId>`, created from the repository's default
 * branch. Merges are `--no-ff` and carry the trailer `LoopX-Proactive: <matterId>`; reverting
 * walks HEAD for commits carrying that trailer, newest first.
 */
import { execFile } from 'node:child_process';
import { appendFileSync, existsSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { HttpError } from './errors.js';

/** Where every sandbox worktree of a repository lives. */
const WORKTREES_DIR = '.worktrees';

/** The hub's own git identity, for when the machine has none of its own. */
const IDENTITY = ['-c', 'user.name=loopx-workbench', '-c', 'user.email=hub@localhost', '-c', 'commit.gpgsign=false'];

/** A git failure: the message is the last line for the person, `stderr` keeps the whole output. */
type GitError = Error & { stderr: string };

function git(cwd: string, args: string[]): Promise<string> {
  return new Promise((resolvePromise, reject) => {
    execFile(
      'git',
      args,
      // Never wait for a password or an editor: there is nobody at this terminal.
      { cwd, maxBuffer: 64 * 1024 * 1024, env: { ...process.env, GIT_TERMINAL_PROMPT: '0', GIT_EDITOR: 'true', LC_ALL: 'C' } },
      (err, stdout, stderr) => {
        if (err) {
          const output = (stderr || err.message).trim();
          const failure = new Error(output.split('\n').filter(Boolean).slice(-1)[0] || `git ${args[0]} failed`) as GitError;
          failure.stderr = output;
          reject(failure);
        } else {
          resolvePromise(stdout);
        }
      },
    );
  });
}

/** Like `git`, but a commit falls back to the hub's own identity when the machine has none. */
async function committing(cwd: string, args: string[]): Promise<string> {
  // Decided before the first attempt: a commit command that fails part-way (revert applies its
  // patch before it needs an identity) leaves the working directory dirty for a retry to trip on.
  const known = await git(cwd, ['config', 'user.name']).then(() => true, () => false)
    && await git(cwd, ['config', 'user.email']).then(() => true, () => false);
  return git(cwd, known ? args : [...IDENTITY, ...args]);
}

/** True when two paths are the same directory, however they are spelled. */
function samePath(a: string, b: string): boolean {
  const real = (p: string) => {
    try {
      return realpathSync(p);
    } catch {
      return resolve(p);
    }
  };
  return real(a) === real(b);
}

/** True when a local branch of that name exists. */
async function branchExists(cwd: string, branch: string): Promise<boolean> {
  return git(cwd, ['show-ref', '--verify', '--quiet', `refs/heads/${branch}`]).then(() => true, () => false);
}

/** Branch ownership comes from Git's records. Paths can contain newlines. */
async function registeredWorktrees(cwd: string) {
  const out = await git(cwd, ['worktree', 'list', '--porcelain', '-z']);
  return out.split('\0\0').filter(Boolean).map(record => {
    const [first, ...fields] = record.split('\0');
    if (!first?.startsWith('worktree ')) throw new HttpError(409, '无法读取 Git 工作树记录');
    const branch = fields.find(field => field.startsWith('branch refs/heads/'));
    return { root: first.slice('worktree '.length), branch: branch?.slice('branch refs/heads/'.length) };
  });
}

async function ownsSlot(repo: string, registered: Awaited<ReturnType<typeof registeredWorktrees>>, root: string, branch: string): Promise<boolean> {
  const path = lstatSync(root, { throwIfNoEntry: false });
  if (!path) return false;
  const conflict = () => new HttpError(409, `${root} 已存在，但无法确认它是本仓库的工作树，请先核对目录中的改动`);
  const slot = registered.find(tree => samePath(tree.root, root));
  if (!slot || !path.isDirectory() || !existsSync(join(root, '.git'))) throw conflict();
  if (slot.branch !== branch) {
    throw new HttpError(409, `工作树 ${root} 当前未检出分支 ${branch}，请先核对工作树中的改动`);
  }
  // The registration can outlive its checkout. Check both directions of the
  // link, including when two worktrees of this repository traded places.
  const [common, gitDir, head] = await Promise.all([
    git(repo, ['rev-parse', '--path-format=absolute', '--git-common-dir']),
    git(root, ['rev-parse', '--absolute-git-dir']),
    git(root, ['symbolic-ref', '--quiet', 'HEAD']),
  ]).then(values => values.map(out => out.replace(/\n$/, ''))).catch(() => { throw conflict(); });
  if (head !== `refs/heads/${branch}` || !samePath(dirname(gitDir), join(common, 'worktrees'))) throw conflict();
  let linked: string;
  try {
    linked = readFileSync(join(gitDir, 'gitdir'), 'utf8').replace(/\n$/, '');
  } catch { throw conflict(); }
  if (!samePath(resolve(gitDir, linked), join(root, '.git'))) throw conflict();
  return true;
}

/** Keeps `<repo>/.worktrees/` out of `git status`, without touching the tracked .gitignore. */
async function ignoreWorktreesDir(main: string): Promise<void> {
  const ignored = await git(main, ['check-ignore', '--quiet', `${WORKTREES_DIR}/probe`]).then(() => true, () => false);
  if (ignored) return;
  const exclude = join(main, '.git', 'info', 'exclude');
  mkdirSync(dirname(exclude), { recursive: true });
  const current = existsSync(exclude) ? readFileSync(exclude, 'utf8') : '';
  appendFileSync(exclude, `${current && !current.endsWith('\n') ? '\n' : ''}/${WORKTREES_DIR}/\n`);
}

/** A repository the sandbox can work in: a working directory with at least one commit. */
async function assertRepository(repoPath: string): Promise<void> {
  let bare: string;
  try {
    bare = (await git(repoPath, ['rev-parse', '--is-bare-repository'])).trim();
  } catch {
    throw new HttpError(400, `${repoPath} 不是 git 仓库`);
  }
  if (bare === 'true') throw new HttpError(400, `${repoPath} 是 bare 仓库，沙盒需要一个能写的工作区`);
  const hasCommit = await git(repoPath, ['rev-parse', '--verify', '--quiet', 'HEAD^{commit}']).then(() => true, () => false);
  if (!hasCommit) throw new HttpError(400, `${repoPath} 还没有任何提交，沙盒分支无从切出；请先提交一次`);
}

/** Matter ids name branches and directories; keep them to safe characters. */
function assertMatterId(matterId: string): void {
  if (!/^[\w.-]+$/.test(matterId)) {
    throw new HttpError(400, `事项 ID 只能包含字母、数字、点、横线和下划线，收到的是 "${matterId}"`);
  }
}

/** Head-changing work happens in the repository's own working directory, on the default branch, clean. */
async function assertReadyForHead(repoPath: string, base: string, doing: string): Promise<void> {
  const on = await git(repoPath, ['symbolic-ref', '--quiet', '--short', 'HEAD']).then(s => s.trim(), () => '');
  if (on !== base) {
    throw new HttpError(409, on
      ? `仓库主工作区当前在 "${on}" 上，不在默认分支 "${base}"；系统不会自动切分支，请手动切回后再${doing}`
      : `仓库主工作区不在任何分支上（分离 HEAD）；系统不会自动切分支，请手动检出 "${base}" 后再${doing}`);
  }
  const dirty = await git(repoPath, ['status', '--porcelain']);
  if (dirty.trim()) throw new HttpError(409, `仓库主工作区有未提交的改动；为避免覆盖，请先提交或清理后再${doing}`);
}

/** True when the message's trailer block (its last paragraph) carries exactly that trailer line. */
function carriesTrailer(body: string, trailer: string): boolean {
  const paragraphs = body.split(/\n[ \t]*\n/).filter(p => p.trim().length > 0);
  if (paragraphs.length === 0) return false;
  return paragraphs[paragraphs.length - 1].split('\n').some(line => line.trimEnd() === trailer);
}

/** Per-file change counts of a sandbox branch, against its merge-base with the default branch. */
export interface SandboxChanges {
  files: { path: string; additions: number; deletions: number }[];
}

/** Bounded unified diff of a sandbox branch against its merge-base with the default branch. */
export interface SandboxDiff extends SandboxChanges {
  patch: string;
  truncated: boolean;
}

/** Command executor hook used by PR publishing so tests can verify exact git/gh arguments offline. */
export type SandboxCommandRunner = (cmd: string, args: string[], cwd: string) => Promise<{ stdout: string; stderr: string }>;

/** Evidence attached to a sandbox pull request body. */
export interface SandboxPullRequestInput {
  /** Exact commit verified by the build, before any test command ran. */
  candidateSha?: string;
  title: string;
  summary: string;
  metricSummary?: string;
  evidence?: string[];
  testReport?: string;
  screenshots?: Array<{ label: string; path: string }>;
  remote?: string;
  draft?: boolean;
  runner?: SandboxCommandRunner;
}

export interface SandboxPullRequestResult {
  /** Null when the branch is ready locally but no PR could be created. */
  url: string | null;
  number: number | null;
  branch: string;
  base: string;
  title: string;
  body: string;
  pushed: boolean;
  localBranch: boolean;
  error?: string;
}

const MAX_PATCH_BYTES = 256 * 1024;

const SENSITIVE_PR_PATTERNS: Array<{ label: string; pattern: RegExp }> = [
  { label: 'private absolute path', pattern: /(?:^|[\s(`"'])\/(?:home|Users|root|data00|data|private|tmp|var\/tmp|mnt|workdir)\/[^\s`'")]+/m },
  { label: 'private absolute path', pattern: /\b[A-Za-z]:\\(?:Users|Documents and Settings|ProgramData)\\[^\s`'")]+/i },
  { label: 'local file URL', pattern: /\bfile:\/\//i },
  { label: 'private key', pattern: /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/ },
  { label: 'credential', pattern: /\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16})\b/ },
  { label: 'authorization header', pattern: /\b(?:authorization|proxy-authorization)\s*:\s*\S+/i },
  { label: 'authorization token', pattern: /\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}/i },
  { label: 'credential assignment', pattern: /\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key)\s*[:=]\s*["']?[^\s"'`]+/i },
  { label: 'credentialed URL', pattern: /\b[a-z][a-z0-9+.-]*:\/\/[^/\s:@]+:[^/\s@]+@/i },
  { label: 'database connection string', pattern: /\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp):\/\/[^\s]+/i },
];

function publicPrText(raw: unknown, label: string, maxLength: number): string {
  if (typeof raw !== 'string') throw new HttpError(422, `PR ${label} must be text; remote publication blocked`);
  const text = raw.replace(/<!--[\s\S]*?-->/g, '').trim().slice(0, maxLength);
  for (const { label: kind, pattern } of SENSITIVE_PR_PATTERNS) {
    if (pattern.test(text)) {
      throw new HttpError(422, `PR ${label} appears to contain a ${kind}; remote publication blocked and the local branch was preserved`);
    }
  }
  return text;
}

/** Keep exact commands and aggregate results, not raw stdout/stderr with local stack paths. */
function publicTestReport(raw: string): string {
  const lines = raw.replace(/<!--[\s\S]*?-->/g, '').split('\n');
  const summary = /(?:^\s*(?:\$|>)\s+\S|^\s*(?:not ok|ok)\b|\b\d+\s+(?:pass(?:ed|ing)?|fail(?:ed|ing)?|tests?|suites?|skipped|todo)\b|\b(?:tests?|suites?|pass|fail)\s*[:=]\s*\d+|^\s*(?:Test Files|Tests|Snapshots|Time)\b|\bPASS\b|\bFAIL\b)/i;
  return lines.filter(line => summary.test(line)).slice(-80).join('\n').slice(0, 6_000);
}

function runCommand(cmd: string, args: string[], cwd: string): Promise<{ stdout: string; stderr: string }> {
  return new Promise((resolvePromise, reject) => {
    execFile(
      cmd,
      args,
      { cwd, maxBuffer: 16 * 1024 * 1024, timeout: 60_000, env: { ...process.env, GIT_TERMINAL_PROMPT: '0', GIT_EDITOR: 'true', LC_ALL: 'C' } },
      (err, stdout, stderr) => {
        if (err) {
          const output = (stderr || err.message).trim();
          const failure = new Error(output.split('\n').filter(Boolean).slice(-1)[0] || `${cmd} ${args[0] ?? ''} failed`) as GitError;
          failure.stderr = output;
          reject(failure);
        } else {
          resolvePromise({ stdout, stderr });
        }
      },
    );
  });
}

/** Formats a public-safe PR body with metric context, evidence, tests, and visual artifacts. */
export function formatPullRequestBody(input: SandboxPullRequestInput, changes: SandboxChanges): string {
  const sections: string[] = [];
  const summary = publicPrText(input.summary, 'summary', 4_000);
  if (summary) sections.push(`## Summary\n\n${summary}`);
  const metricSummary = publicPrText(input.metricSummary ?? '', 'metric context', 1_000);
  if (metricSummary) sections.push(`## Metric Context\n\n${metricSummary}`);
  if (input.evidence?.length) {
    const evidence = input.evidence.slice(0, 20).map(item => `- ${publicPrText(item, 'evidence', 1_000)}`);
    sections.push(`## Grounded Evidence\n\n${evidence.join('\n')}`);
  }
  if (changes.files.length) {
    const totalAdd = changes.files.reduce((sum, file) => sum + file.additions, 0);
    const totalDel = changes.files.reduce((sum, file) => sum + file.deletions, 0);
    const lines = changes.files.slice(0, 30).map(file => `- \`${file.path.replace(/`/g, '\\`')}\` (+${file.additions} / -${file.deletions})`);
    if (changes.files.length > 30) lines.push(`- ...and ${changes.files.length - 30} more file(s)`);
    sections.push(`## Changed Files (${changes.files.length} files, +${totalAdd} / -${totalDel})\n\n${lines.join('\n')}`);
  }
  const testReport = input.testReport ? publicTestReport(input.testReport) : '';
  sections.push(`## Test & Verification\n\n${testReport
    ? publicPrText(testReport, 'test report', 6_000)
    : 'No shareable test command or aggregate result was produced. Review the local verification state before merging.'}`);
  if (input.screenshots?.length) {
    const items = input.screenshots.map(shot => {
      const label = publicPrText(shot.label, 'screenshot label', 120);
      const rawPath = typeof shot.path === 'string' ? shot.path : '';
      const basename = rawPath.split(/[\\/]/).filter(Boolean).at(-1) ?? rawPath;
      const name = publicPrText(basename, 'screenshot name', 200);
      return `- ${label}: \`${name}\``;
    });
    sections.push(`## Visual Evidence\n\n${items.join('\n')}`);
  }
  sections.push('---\n*Opened by LoopX Workbench Sandbox · Human review and merge required. LoopX never merges automatically.*');
  return sections.join('\n\n');
}

function parsePullRequestUrl(output: string): { url: string; number: number | null } {
  const match = output.match(/https?:\/\/[^\s)]+\/pull\/(\d+)/)
    ?? output.match(/https?:\/\/[^\s)]+\/merge_requests\/(\d+)/)
    ?? output.match(/https?:\/\/[^\s)]+/);
  if (!match) return { url: '', number: null };
  return { url: match[0], number: match[1] ? Number(match[1]) : null };
}

/** The default branch of a repository: `origin/HEAD` when it names one, else main, else master. */
async function defaultBranch(cwd: string): Promise<string> {
  const head = await git(cwd, ['symbolic-ref', '--short', 'refs/remotes/origin/HEAD']).then(s => s.trim(), () => '');
  if (head.startsWith('origin/') && (await branchExists(cwd, head.slice('origin/'.length)))) return head.slice('origin/'.length);
  for (const name of ['main', 'master']) if (await branchExists(cwd, name)) return name;
  throw new HttpError(400, `${cwd} 没有可认的默认分支：没有 origin/HEAD，也没有 main 或 master`);
}

export class ProactiveSandbox {
  /** The branch a matter's sandbox lives on: `loopx/proactive/<matterId>`. */
  static branchFor(matterId: string): string {
    return `loopx/proactive/${matterId}`;
  }

  /** Where a matter's sandbox worktree lives: `<repo>/.worktrees/loopx-proactive-<matterId>`. */
  private static worktreeFor(repoPath: string, matterId: string): string {
    return join(resolve(repoPath), WORKTREES_DIR, `loopx-proactive-${matterId}`);
  }

  /**
   * Creates the worktree `<repo>/.worktrees/loopx-proactive-<matterId>` on
   * `loopx/proactive/<matterId>`, branching from the default branch. When both already exist
   * they are reused as-is (a discarded run starts over; a live one continues). Rejects a
   * repository with no commits, a bare repo, or a branch name already checked out elsewhere.
   */
  async prepare(repoPath: string, matterId: string): Promise<{ root: string; branch: string }> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    await assertRepository(repo);
    const branch = ProactiveSandbox.branchFor(matterId);
    const root = ProactiveSandbox.worktreeFor(repoPath, matterId);
    await ignoreWorktreesDir(repo);
    await git(repo, ['worktree', 'prune']);
    const registered = await registeredWorktrees(repo);
    const hasBranch = await branchExists(repo, branch);
    if (await ownsSlot(repo, registered, root, branch)) {
      if (!hasBranch) throw new HttpError(409, `沙盒 worktree ${root} 还在，但它的分支 ${branch} 已不存在；请手动删掉这个目录后重试`);
      return { root, branch }; // a live run continues where it is
    }
    if (hasBranch) {
      // The worktree was lost but the branch lives: hang a fresh checkout of it back on.
      const elsewhere = registered.find(tree => tree.branch === branch);
      if (elsewhere) throw new HttpError(409, `分支 ${branch} 已在别处检出（${elsewhere.root}），请先处理那个工作树`);
      await git(repo, ['worktree', 'add', '--quiet', root, branch]).catch((err: GitError) => {
        throw new HttpError(409, `无法把分支 ${branch} 挂回 ${root}，${err.message}`);
      });
      return { root, branch };
    }
    // A fresh run branches from the default branch; git itself refuses a branch checked out elsewhere.
    const base = await defaultBranch(repo);
    await git(repo, ['worktree', 'add', '--quiet', '-b', branch, root, base]).catch((err: GitError) => {
      throw new HttpError(409, `无法从 ${base} 切出沙盒分支 ${branch}：${err.message}`);
    });
    return { root, branch };
  }

  /**
   * What the matter's branch changed: `git diff --numstat` from its merge-base with the
   * default branch to one commit. Binary files count as 0/0 and are listed.
   */
  async changes(repoPath: string, matterId: string, candidateSha?: string): Promise<SandboxChanges> {
    const { files } = await this.comparison(repoPath, matterId, candidateSha);
    return { files };
  }

  private async comparison(repoPath: string, matterId: string, candidateSha?: string) {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    await assertRepository(repo);
    const branch = ProactiveSandbox.branchFor(matterId);
    if (!(await branchExists(repo, branch))) throw new HttpError(404, `沙盒分支 ${branch} 不存在：该事项还没有准备过沙盒`);
    const tip = candidateSha ?? (await git(repo, ['rev-parse', '--verify', `refs/heads/${branch}`])).trim();
    if (!/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(tip)) throw new HttpError(409, '无法确定沙盒提交');
    const base = await defaultBranch(repo);
    const mergeBase = (await git(repo, ['merge-base', base, tip])).trim();
    const numstat = await git(repo, ['diff', '--numstat', mergeBase, tip, '--']);
    const files: SandboxChanges['files'] = [];
    for (const line of numstat.split('\n')) {
      if (!line.trim()) continue;
      const first = line.indexOf('\t');
      const second = line.indexOf('\t', first + 1);
      const additions = line.slice(0, first);
      const deletions = line.slice(first + 1, second);
      // A binary file is one `-` per side: still listed, counted as nothing.
      files.push({
        path: line.slice(second + 1),
        additions: additions === '-' ? 0 : Number(additions),
        deletions: deletions === '-' ? 0 : Number(deletions),
      });
    }
    return { files, repo, mergeBase, tip };
  }

  /** Read both the stats and patch from the same immutable comparison. */
  async diffText(repoPath: string, matterId: string, candidateSha?: string): Promise<SandboxDiff> {
    const { files, repo, mergeBase, tip } = await this.comparison(repoPath, matterId, candidateSha);
    const raw = await git(repo, ['diff', '--no-color', mergeBase, tip, '--']);
    const truncated = Buffer.byteLength(raw, 'utf8') > MAX_PATCH_BYTES;
    return { files, patch: truncated ? raw.slice(0, MAX_PATCH_BYTES) : raw, truncated };
  }

  /**
   * Commits all remaining edits inside the isolated worktree. The worktree belongs exclusively
   * to this matter, so staging its complete contents cannot touch the user's main checkout.
   */
  async commitAll(repoPath: string, matterId: string, message: string): Promise<{ committed: boolean; sha: string }> {
    assertMatterId(matterId);
    const root = ProactiveSandbox.worktreeFor(repoPath, matterId);
    const repo = resolve(repoPath);
    if (!await ownsSlot(repo, await registeredWorktrees(repo), root, ProactiveSandbox.branchFor(matterId))) {
      throw new HttpError(404, `沙盒 worktree 不存在：${root}`);
    }
    const status = await git(root, ['status', '--porcelain']);
    if (!status.trim()) {
      return { committed: false, sha: (await git(root, ['rev-parse', 'HEAD'])).trim() };
    }
    await git(root, ['add', '-A']);
    const trailer = `LoopX-Proactive: ${matterId}`;
    const subject = message.trim().slice(0, 160) || `Implement loop solution ${matterId}`;
    await committing(root, ['commit', '-m', `${subject}\n\n${trailer}`]);
    return { committed: true, sha: (await git(root, ['rev-parse', 'HEAD'])).trim() };
  }

  /** Test results belong to one linked checkout and commit. Never reset a user's changes. */
  async assertCandidate(repoPath: string, matterId: string, sha: string): Promise<void> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    const root = ProactiveSandbox.worktreeFor(repo, matterId);
    const branch = ProactiveSandbox.branchFor(matterId);
    if (!await ownsSlot(repo, await registeredWorktrees(repo), root, branch)) {
      throw new HttpError(409, '沙盒工作树已丢失，请重新构建');
    }
    const status = await git(root, ['status', '--porcelain=v2', '--branch', '-z', '--untracked-files=no']);
    const fields = status.split('\0').filter(Boolean);
    if (!fields.includes(`# branch.head ${branch}`) || !fields.includes(`# branch.oid ${sha}`)
      || fields.some(field => !field.startsWith('# '))) {
      throw new HttpError(409, '沙盒分支、提交或已跟踪文件已变化，请核对改动后重新构建');
    }
  }

  /**
   * Pushes only the matter's sandbox branch and opens a PR with metric evidence, tests, and
   * visual references. Missing/failed `gh` or a failed push never destroys the verified local
   * branch: callers receive `localBranch: true` plus the manual-review reason. Never merges.
   */
  async createPullRequest(repoPath: string, matterId: string, input: SandboxPullRequestInput): Promise<SandboxPullRequestResult> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    await assertRepository(repo);
    const branch = ProactiveSandbox.branchFor(matterId);
    if (!(await branchExists(repo, branch))) throw new HttpError(404, `沙盒分支 ${branch} 不存在：该事项还没有准备过沙盒`);
    const base = await defaultBranch(repo);
    if ((await git(repo, ['rev-list', '--count', `${base}..${branch}`])).trim() === '0') {
      throw new HttpError(409, `沙盒分支 ${branch} 在 ${base} 之上没有任何提交，无法创建 PR`);
    }
    const changes = await this.changes(repo, matterId);
    if (input.candidateSha !== undefined) await this.assertCandidate(repo, matterId, input.candidateSha);
    let body = '';
    let title = input.title.trim().slice(0, 180) || `Sandbox update (${matterId})`;
    const fallback = (error: unknown, pushed: boolean): SandboxPullRequestResult => ({
      url: null,
      number: null,
      branch,
      base,
      title,
      body,
      pushed,
      localBranch: true,
      error: error instanceof Error ? error.message : String(error),
    });

    try {
      title = publicPrText(title, 'title', 180) || `Sandbox update (${matterId})`;
      body = formatPullRequestBody(input, changes);
    } catch (error) {
      // Nothing has been pushed: unsafe raw logs, local paths, or credentials stay local.
      return fallback(error, false);
    }

    const remote = input.remote?.trim() || 'origin';
    const run = input.runner ?? runCommand;

    try {
      // Do not resolve a mutable local branch again after validating its tip.
      const refspec = input.candidateSha ? `${input.candidateSha}:refs/heads/${branch}` : branch;
      await run('git', ['push', '-u', remote, refspec], repo);
    } catch (error) {
      return fallback(new Error(`推送 ${branch} 到 ${remote} 失败；本地分支已保留，可手动推送或建 PR：${error instanceof Error ? error.message : String(error)}`), false);
    }

    const ghArgs = ['pr', 'create', '--base', base, '--head', branch, '--title', title, '--body', body];
    if (input.draft) ghArgs.push('--draft');
    let stdout = '';
    try {
      ({ stdout } = await run('gh', ghArgs, repo));
    } catch (error) {
      return fallback(new Error(`gh pr create 失败；分支 ${branch} 已推送，可手动建 PR：${error instanceof Error ? error.message : String(error)}`), true);
    }
    const parsed = parsePullRequestUrl(stdout);
    if (!parsed.url) {
      return fallback(new Error(`gh pr create 未返回 PR 链接：${stdout.trim().slice(0, 200) || '(empty)'}；请核对远端 PR`), true);
    }
    return {
      url: parsed.url,
      number: parsed.number,
      branch,
      base,
      title,
      body,
      pushed: true,
      localBranch: false,
    };
  }

  /**
   * Merges the branch back into the default branch with `--no-ff`. The merge happens in the
   * repository's own working directory, which must sit on the default branch and be clean;
   * anything else is an error for the person to see, never a forced switch or stash. The merge
   * commit message ends with the trailer line `LoopX-Proactive: <matterId>`. Returns its SHA.
   */
  async merge(repoPath: string, matterId: string): Promise<{ commit: string }> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    await assertRepository(repo);
    const branch = ProactiveSandbox.branchFor(matterId);
    if (!(await branchExists(repo, branch))) throw new HttpError(404, `沙盒分支 ${branch} 不存在：该事项还没有准备过沙盒`);
    const base = await defaultBranch(repo);
    await assertReadyForHead(repo, base, '合入沙盒改动');
    if ((await git(repo, ['rev-list', '--count', `${base}..${branch}`])).trim() === '0') {
      throw new HttpError(409, `沙盒分支 ${branch} 在 ${base} 之上没有任何提交，无东西可合入`);
    }
    const message = `Merge sandbox branch ${branch}\n\nLoopX-Proactive: ${matterId}`;
    let out: string;
    try {
      out = await committing(repo, ['merge', '--no-ff', branch, '-m', message]);
    } catch (err) {
      // A half-made merge is worse than none: hand the working directory back exactly as it was.
      await git(repo, ['merge', '--abort']).catch(() => undefined);
      throw new HttpError(409, `把 ${branch} 合入 ${base} 失败，已整体回滚：${err instanceof Error ? err.message : String(err)}`);
    }
    if (/already up to date/i.test(out)) {
      throw new HttpError(409, `沙盒分支 ${branch} 在 ${base} 之上没有任何提交，无东西可合入`);
    }
    return { commit: (await git(repo, ['rev-parse', 'HEAD'])).trim() };
  }

  /** Remove the owned checkout and branch. An unrelated directory is never cleanup evidence. */
  async discard(repoPath: string, matterId: string): Promise<void> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    const branch = ProactiveSandbox.branchFor(matterId);
    const root = ProactiveSandbox.worktreeFor(repoPath, matterId);
    const inRepo = await git(repo, ['rev-parse', '--git-dir']).then(() => true, () => false);
    if (!inRepo) {
      await ownsSlot(repo, [], root, branch);
      return;
    }
    await git(repo, ['worktree', 'prune']);
    const registered = await registeredWorktrees(repo);
    if (await ownsSlot(repo, registered, root, branch)) await git(repo, ['worktree', 'remove', '--force', root]);
    await git(repo, ['branch', '-D', branch]).catch((err: GitError) => {
      if (/not found/i.test(`${err.message} ${err.stderr ?? ''}`)) return; // gone is fine; the rest is worth seeing
      throw new HttpError(409, `无法删除分支 ${branch}：${err.message}`);
    });
  }

  /**
   * Reverts every commit reachable from HEAD whose message carries the trailer
   * `LoopX-Proactive: <matterId>` (or legacy `LooChat-Proactive: <matterId>`, exact id — `m-1` must not match `m-10`), newest first,
   * each as its own revert commit; history is rewritten never. A conflict rolls the whole
   * revert back and throws. Returns the reverted SHAs; empty when nothing carries the trailer.
   */
  async revert(repoPath: string, matterId: string): Promise<{ commits: string[] }> {
    assertMatterId(matterId);
    const repo = resolve(repoPath);
    await assertRepository(repo);
    const base = await defaultBranch(repo);
    await assertReadyForHead(repo, base, '撤回改动');
    const trailers = [`LoopX-Proactive: ${matterId}`, `LooChat-Proactive: ${matterId}`];
    // Merge commits carry the trailer too, but undoing a merge is a different animal (`-m`) that
    // would swallow the per-commit reverts: only the sandbox's own commits are reverted.
    // Known edge: reverting the same merge a second time finds the original commits still
    // reachable and conflicts on the already-absent changes — that refusal (whole rollback,
    // clear error) is deliberate; reverted commits carry no marker, and none is added, since
    // that would mean messages the contract does not specify.
    const head = (await git(repo, ['rev-parse', 'HEAD'])).trim();
    const log = await git(repo, ['log', '--no-merges', '--format=%H%x1f%B%x1e', head]);
    const victims: string[] = [];
    for (const record of log.split('\x1e')) {
      const separator = record.indexOf('\x1f');
      const sha = record.slice(0, separator).trim();
      if (!/^[0-9a-f]{40}$/.test(sha)) continue;
      if (trailers.some(trailer => carriesTrailer(record.slice(separator + 1), trailer))) victims.push(sha);
    }
    if (victims.length === 0) return { commits: [] }; // git log listed them newest first; nothing to undo
    // Publish only a complete batch: aborting one revert cannot undo earlier revert commits.
    const root = mkdtempSync(join(tmpdir(), 'loopx-revert-'));
    try {
      await git(repo, ['worktree', 'add', '--quiet', '--detach', root, head]);
      for (const sha of victims) {
        try {
          await committing(root, ['revert', '--no-edit', sha]);
        } catch (err) {
          throw new HttpError(409, `撤回 ${sha} 时冲突，整次撤回已回滚：${err instanceof Error ? err.message : String(err)}`);
        }
      }
      await assertReadyForHead(repo, base, '撤回改动');
      if ((await git(repo, ['rev-parse', 'HEAD'])).trim() !== head) {
        throw new HttpError(409, '撤回期间目标分支已变化，未应用撤回，请重试');
      }
      const tip = (await git(root, ['rev-parse', 'HEAD'])).trim();
      await git(repo, ['merge', '--ff-only', tip]);
      return { commits: victims };
    } finally {
      await git(repo, ['worktree', 'remove', '--force', root]).catch(() => undefined);
      rmSync(root, { recursive: true, force: true });
    }
  }
}
