import { execFile as nodeExecFile, spawn as nodeSpawn, type ChildProcess } from 'node:child_process';
import { existsSync, globSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { isAbsolute, join, dirname } from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(nodeExecFile);

const SAFE_HOST_ALIAS = /^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$/;
const MAX_CONFIG_FILES = 64;
const MAX_HOST_ALIASES = 512;
const MAX_ERROR_CHARS = 240;
const MIN_NODE_VERSION: readonly [number, number, number] = [24, 21, 0];

export const SSH_RELAY_PORT_BASE = 18796;
export const SSH_RELAY_PORT_SPAN = 200;

export const LOOPX_INSTALL_COMMAND =
  'curl -fsSL https://raw.githubusercontent.com/loopx-project/loopx/main/scripts/install-from-github.sh | bash';
export const NODE_UPGRADE_COMMAND = 'nvm install 24 && nvm alias default 24';

export type SshTunnelFailure =
  | 'no_ssh'
  | 'host_key'
  | 'auth'
  | 'unreachable'
  | 'forward_denied'
  | 'ssh_failed';

export type SshProbeFailure =
  | SshTunnelFailure
  | 'loopx_missing'
  | 'node_too_old'
  | 'workbench_missing';

export interface HostSshBridge {
  alias: string;
  /** Remote loopback port forwarded via `ssh -R 127.0.0.1:<remotePort>:127.0.0.1:<hubPort>`. */
  remotePort: number;
}

export interface SshHostProbeResult {
  alias: string;
  ok: boolean;
  code?: SshProbeFailure;
  error?: string;
  remediationCommand?: string;
  details?: {
    loopxPath?: string;
    nodeVersion?: string;
    workbenchState?: string;
  };
}

export interface SshTunnelSnapshot {
  state: 'connecting' | 'connected' | 'error' | 'stopped';
  code?: SshTunnelFailure;
  error?: string;
}

export interface SshCommandResult {
  code: number;
  stdout: string;
  stderr: string;
}

export interface SshBridgeDeps {
  sshConfigPath?: string;
  spawn?: typeof nodeSpawn;
  runCommand?: (
    command: string,
    args: string[],
    opts?: { input?: string; timeoutMs?: number },
  ) => Promise<SshCommandResult>;
  tunnelReadyGraceMs?: number;
  baseRetryMs?: number;
  maxRetryMs?: number;
}

export function isSafeSshAlias(value: unknown): value is string {
  return typeof value === 'string' && SAFE_HOST_ALIAS.test(value);
}

function tokenizeConfigLine(line: string): string[] {
  const tokens: string[] = [];
  let current = '';
  let quote: '"' | "'" | null = null;
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i];
    if (quote) {
      if (ch === quote) quote = null;
      else current += ch;
      continue;
    }
    if (ch === '#') break;
    if (ch === '"' || ch === "'") {
      quote = ch;
      continue;
    }
    if (/\s/.test(ch)) {
      if (current) {
        tokens.push(current);
        current = '';
      }
      continue;
    }
    current += ch;
  }
  if (current) tokens.push(current);
  return tokens;
}

function expandHome(raw: string): string {
  if (raw === '~') return homedir();
  if (raw.startsWith('~/')) return join(homedir(), raw.slice(2));
  return raw;
}

function includePaths(pattern: string, sshDir: string): string[] {
  const expanded = expandHome(pattern);
  const fullPattern = isAbsolute(expanded) ? expanded : join(sshDir, expanded);
  try {
    return globSync(fullPattern).sort();
  } catch {
    return existsSync(fullPattern) ? [fullPattern] : [];
  }
}

/** Return explicit, shell-safe OpenSSH Host aliases without exposing config details. */
export function listConfiguredSshHosts(configPath?: string): string[] {
  const root = expandHome(configPath || join(homedir(), '.ssh', 'config'));
  const sshDir = dirname(root);
  const visited = new Set<string>();
  const aliases: string[] = [];
  const seen = new Set<string>();

  const visit = (candidate: string): void => {
    if (visited.size >= MAX_CONFIG_FILES || aliases.length >= MAX_HOST_ALIASES) return;
    let resolved: string;
    try {
      resolved = realpathSync(candidate);
      if (!statSync(resolved).isFile()) return;
    } catch {
      return;
    }
    if (visited.has(resolved)) return;
    visited.add(resolved);

    let lines: string[];
    try {
      lines = readFileSync(resolved, 'utf8').split(/\r?\n/);
    } catch {
      return;
    }

    for (const line of lines) {
      const parts = tokenizeConfigLine(line);
      if (parts.length < 2) continue;
      const directive = parts[0].toLowerCase();
      if (directive === 'include') {
        for (const pattern of parts.slice(1)) {
          for (const included of includePaths(pattern, sshDir)) {
            visit(included);
          }
        }
        continue;
      }
      if (directive !== 'host') continue;
      for (const alias of parts.slice(1)) {
        if (!SAFE_HOST_ALIAS.test(alias) || seen.has(alias)) continue;
        seen.add(alias);
        aliases.push(alias);
        if (aliases.length >= MAX_HOST_ALIASES) return;
      }
    }
  };

  visit(root);
  return aliases;
}

export function summarizeSshStderr(raw: string): string {
  const lines = raw
    .split(/\r?\n/)
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter((line) => line.length > 0 && !line.startsWith('Warning: Permanently added'));
  if (lines.length === 0) return '';
  const last = lines[lines.length - 1];
  return last.length > MAX_ERROR_CHARS ? `${last.slice(0, MAX_ERROR_CHARS - 3).trimEnd()}...` : last;
}

export function classifySshFailure(stderr: string, exitCode?: number | null): SshTunnelFailure {
  const text = stderr.toLowerCase();
  if (text.includes('enoent') || text.includes('command not found')) return 'no_ssh';
  if (
    text.includes('remote port forwarding failed')
    || text.includes('administratively prohibited')
    || text.includes('cannot listen to port')
    || text.includes('address already in use')
  ) {
    return 'forward_denied';
  }
  if (
    text.includes('host key verification failed')
    || text.includes('remote host identification has changed')
  ) {
    return 'host_key';
  }
  if (
    text.includes('permission denied')
    || text.includes('authentication failed')
    || text.includes('too many authentication failures')
  ) {
    return 'auth';
  }
  if (
    text.includes('could not resolve hostname')
    || text.includes('connection timed out')
    || text.includes('operation timed out')
    || text.includes('connection refused')
    || text.includes('network is unreachable')
    || text.includes('no route to host')
    || text.includes('connection reset')
    || text.includes('broken pipe')
  ) {
    return 'unreachable';
  }
  if (exitCode === 127) return 'no_ssh';
  return 'ssh_failed';
}

export function parseNodeVersion(raw: string): [number, number, number] | null {
  const match = raw.trim().match(/^v?(\d+)\.(\d+)\.(\d+)/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function isSupportedNode(raw: string): boolean {
  const parsed = parseNodeVersion(raw);
  if (!parsed) return false;
  for (let i = 0; i < 3; i += 1) {
    if (parsed[i] !== MIN_NODE_VERSION[i]) return parsed[i] > MIN_NODE_VERSION[i];
  }
  return true;
}

const SSH_COMMAND_ENV = { ...process.env, LC_ALL: 'C' };

export async function defaultRunSshCommand(
  command: string,
  args: string[],
  opts: { input?: string; timeoutMs?: number } = {},
): Promise<SshCommandResult> {
  if (opts.input !== undefined) {
    return await new Promise<SshCommandResult>((resolve, reject) => {
      const child = nodeSpawn(command, args, { stdio: ['pipe', 'pipe', 'pipe'], env: SSH_COMMAND_ENV });
      let stdout = '';
      let stderr = '';
      let settled = false;
      const timer = opts.timeoutMs
        ? setTimeout(() => {
            if (settled) return;
            settled = true;
            child.kill('SIGTERM');
            resolve({ code: 124, stdout, stderr: `${stderr}\nConnection timed out` });
          }, opts.timeoutMs)
        : null;
      child.stdout?.setEncoding('utf8');
      child.stderr?.setEncoding('utf8');
      child.stdout?.on('data', (chunk: string) => { stdout += chunk; });
      child.stderr?.on('data', (chunk: string) => { stderr += chunk; });
      child.on('error', (err) => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        reject(err);
      });
      child.on('close', (code) => {
        if (settled) return;
        settled = true;
        if (timer) clearTimeout(timer);
        resolve({ code: code ?? 1, stdout, stderr });
      });
      child.stdin?.end(opts.input, 'utf8');
    });
  }

  try {
    const res = await execFileAsync(command, args, {
      encoding: 'utf8',
      env: SSH_COMMAND_ENV,
      timeout: opts.timeoutMs ?? 20_000,
      maxBuffer: 1024 * 1024,
    });
    return { code: 0, stdout: res.stdout, stderr: res.stderr };
  } catch (err) {
    const error = err as NodeJS.ErrnoException & {
      code?: number | string;
      killed?: boolean;
      stdout?: string;
      stderr?: string;
    };
    if (error.code === 'ENOENT') throw err;
    if (error.killed) {
      return {
        code: 124,
        stdout: error.stdout ?? '',
        stderr: `${error.stderr ?? ''}\nConnection timed out`,
      };
    }
    return {
      code: typeof error.code === 'number' ? error.code : 1,
      stdout: error.stdout ?? '',
      stderr: error.stderr ?? error.message ?? '',
    };
  }
}

// Read-only pre-flight script. Never modifies remote state or packages.
const REMOTE_PROBE_SCRIPT = [
  'PATH="$HOME/.local/bin:$PATH"',
  'if [ -d "$HOME/.nvm/versions/node" ]; then',
  '  for d in $(ls -1d "$HOME/.nvm/versions/node"/v* 2>/dev/null | sort -rV); do',
  '    [ -x "$d/bin/node" ] && PATH="$d/bin:$PATH" && break',
  '  done',
  'fi',
  'export PATH',
  'bin="$HOME/.local/bin/loopx"',
  '[ -x "$bin" ] || bin="$(command -v loopx 2>/dev/null || true)"',
  'node_bin="$(command -v node 2>/dev/null || true)"',
  'node_ver=""',
  '[ -n "$node_bin" ] && node_ver="$("$node_bin" -v 2>/dev/null || true)"',
  'printf "LOOPX_BIN=%s\\n" "$bin"',
  'printf "NODE_VERSION=%s\\n" "$node_ver"',
  'if [ -n "$bin" ]; then',
  '  wb_json="$("$bin" workbench status --format json 2>/dev/null || true)"',
  '  wb_one="$(printf "%s" "$wb_json" | tr "\\r\\n" "  ")"',
  '  printf "WORKBENCH_STATUS=%s\\n" "$wb_one"',
  '  wb_dir=""',
  '  for cand in "${LOOPX_WORKBENCH_DIR:-}" "${LOOPX_WORKBENCH_BUNDLED_DIR:-}" "${LOOPX_WORKBENCH_HOME:-}/apps/workbench" "$HOME/.local/share/loopx-workbench/apps/workbench" "$HOME/.local/share/loochat/apps/workbench" "$HOME/.local/share/loopx/current/apps/workbench"; do',
  '    [ -n "$cand" ] && [ -f "$cand/packages/daemon/dist/index.js" ] && wb_dir="$cand" && break',
  '  done',
  '  if [ -z "$wb_dir" ] && [ -d "$HOME/.local/share/loopx/releases" ]; then',
  '    for rel in $(ls -1d "$HOME/.local/share/loopx/releases"/* 2>/dev/null | sort -r); do',
  '      [ -f "$rel/apps/workbench/packages/daemon/dist/index.js" ] && wb_dir="$rel/apps/workbench" && break',
  '    done',
  '  fi',
  '  printf "WORKBENCH_DIR=%s\\n" "$wb_dir"',
  'fi',
].join('\n');

// Secure remote bootstrap script: reads HUB_URL and HUB_TOKEN from stdin (never argv),
// preserves existing .env settings with mode 0600, ensures LOOPX_WORKBENCH_TOKEN exists,
// and starts/restarts `loopx workbench start --with-core`.
const REMOTE_BOOTSTRAP_SCRIPT = [
  'set -eu',
  'umask 077',
  'PATH="$HOME/.local/bin:$PATH"',
  'if [ -d "$HOME/.nvm/versions/node" ]; then',
  '  for d in $(ls -1d "$HOME/.nvm/versions/node"/v* 2>/dev/null | sort -rV); do',
  '    [ -x "$d/bin/node" ] && PATH="$d/bin:$PATH" && break',
  '  done',
  'fi',
  'export PATH',
  'IFS= read -r HUB_URL',
  'IFS= read -r HUB_TOKEN',
  '[ -n "$HUB_URL" ] && [ -n "$HUB_TOKEN" ] || { echo "missing hub credentials on stdin" >&2; exit 2; }',
  'bin="$HOME/.local/bin/loopx"',
  '[ -x "$bin" ] || bin="$(command -v loopx 2>/dev/null || true)"',
  '[ -n "$bin" ] || { echo "loopx not found on remote" >&2; exit 127; }',
  'state_dir="${WORKBENCH_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/loopx-workbench}"',
  'mkdir -p "$state_dir"',
  'chmod 700 "$state_dir" 2>/dev/null || true',
  'env_file="$state_dir/.env"',
  'tmp_file="$state_dir/.env.ssh-join.$$"',
  'has_wb_token=0',
  'if [ -f "$env_file" ]; then',
  '  while IFS= read -r line || [ -n "$line" ]; do',
  '    case "$line" in',
  '      LOOPX_WORKBENCH_HUB_URL=*|LOOPX_WORKBENCH_HUB_TOKEN=*|LOOCHAT_HUB_URL=*|LOOCHAT_HUB_TOKEN=*|CALLI_HUB_URL=*|CALLI_HUB_TOKEN=*) continue ;;',
  '      LOOPX_WORKBENCH_TOKEN=*) has_wb_token=1 ;;',
  '    esac',
  '    printf "%s\\n" "$line"',
  '  done < "$env_file" > "$tmp_file"',
  'else',
  '  : > "$tmp_file"',
  'fi',
  'if [ "$has_wb_token" -eq 0 ]; then',
  '  wb_tok="$(node -e "console.log(require(\'node:crypto\').randomBytes(24).toString(\'hex\'))" 2>/dev/null || openssl rand -hex 24)"',
  '  printf "LOOPX_WORKBENCH_TOKEN=%s\\n" "$wb_tok" >> "$tmp_file"',
  'fi',
  'printf "LOOPX_WORKBENCH_HUB_URL=%s\\n" "$HUB_URL" >> "$tmp_file"',
  'printf "LOOPX_WORKBENCH_HUB_TOKEN=%s\\n" "$HUB_TOKEN" >> "$tmp_file"',
  'chmod 600 "$tmp_file"',
  'mv "$tmp_file" "$env_file"',
  '"$bin" workbench stop --state-dir "$state_dir" >/dev/null 2>&1 || true',
  '"$bin" workbench start --with-core --state-dir "$state_dir" --format json',
].join('\n');

function parseKeyValues(stdout: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const line of stdout.split(/\r?\n/)) {
    const idx = line.indexOf('=');
    if (idx <= 0) continue;
    out[line.slice(0, idx).trim()] = line.slice(idx + 1).trim();
  }
  return out;
}

function classifyWorkbenchErrorCode(code: string): 'workbench_missing' | 'node_too_old' | null {
  if (code === 'workbench_not_installed' || code === 'workbench_build_required') {
    return 'workbench_missing';
  }
  if (code === 'node_unsupported' || code === 'node_too_old' || code === 'unsupported_node') {
    return 'node_too_old';
  }
  return null;
}

export async function probeRemoteSshHost(
  alias: string,
  deps: SshBridgeDeps = {},
): Promise<SshHostProbeResult> {
  const run = deps.runCommand ?? defaultRunSshCommand;
  let result: SshCommandResult;
  try {
    result = await run(
      'ssh',
      ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '--', alias, REMOTE_PROBE_SCRIPT],
      { timeoutMs: 20_000 },
    );
  } catch (err) {
    const error = err as NodeJS.ErrnoException;
    const code: SshTunnelFailure = error.code === 'ENOENT' ? 'no_ssh' : 'ssh_failed';
    return {
      alias,
      ok: false,
      code,
      error: code === 'no_ssh'
        ? 'OpenSSH client (`ssh`) is not available on this machine.'
        : `Failed to run ssh for ${alias}: ${error.message}`,
    };
  }

  if (result.code !== 0) {
    const code = classifySshFailure(result.stderr, result.code);
    const detail = summarizeSshStderr(result.stderr);
    const remediation = code === 'auth' || code === 'host_key'
      ? `ssh ${alias}`
      : undefined;
    return {
      alias,
      ok: false,
      code,
      error: detail || `SSH connection to ${alias} failed (exit ${result.code}).`,
      ...(remediation ? { remediationCommand: remediation } : {}),
    };
  }

  const kv = parseKeyValues(result.stdout);
  const loopxBin = kv.LOOPX_BIN || '';
  const nodeVersion = kv.NODE_VERSION || '';
  const details = {
    ...(loopxBin ? { loopxPath: loopxBin } : {}),
    ...(nodeVersion ? { nodeVersion } : {}),
  };

  if (!loopxBin) {
    return {
      alias,
      ok: false,
      code: 'loopx_missing',
      error: `LoopX is not installed on ${alias}.`,
      remediationCommand: LOOPX_INSTALL_COMMAND,
      details,
    };
  }

  if (!nodeVersion || !isSupportedNode(nodeVersion)) {
    const found = nodeVersion || 'not found';
    return {
      alias,
      ok: false,
      code: 'node_too_old',
      error: `Node.js 24.21.0 or newer is required on ${alias} (found ${found}).`,
      remediationCommand: NODE_UPGRADE_COMMAND,
      details,
    };
  }

  let wbStatus: Record<string, unknown> | null = null;
  if (kv.WORKBENCH_STATUS) {
    try {
      const parsed = JSON.parse(kv.WORKBENCH_STATUS);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        wbStatus = parsed as Record<string, unknown>;
      }
    } catch {
      wbStatus = null;
    }
  }

  if (wbStatus && wbStatus.ok === false) {
    const wbError = typeof wbStatus.error === 'string' ? wbStatus.error : '';
    const wbCode = typeof wbStatus.error_code === 'string' ? wbStatus.error_code : '';
    const structuredFailure = classifyWorkbenchErrorCode(wbCode);
    if (structuredFailure === 'node_too_old') {
      return {
        alias,
        ok: false,
        code: 'node_too_old',
        error: wbError || `Node.js 24.21.0 or newer is required on ${alias}.`,
        remediationCommand: NODE_UPGRADE_COMMAND,
        details,
      };
    }
    if (structuredFailure === 'workbench_missing') {
      return {
        alias,
        ok: false,
        code: 'workbench_missing',
        error: wbError || `LoopX Workbench bundle is not installed on ${alias}.`,
        remediationCommand: LOOPX_INSTALL_COMMAND,
        details,
      };
    }
    if (wbError.toLowerCase().includes('node.js 24.21.0')) {
      return {
        alias,
        ok: false,
        code: 'node_too_old',
        error: wbError,
        remediationCommand: NODE_UPGRADE_COMMAND,
        details,
      };
    }
    if (wbError.toLowerCase().includes('workbench')) {
      return {
        alias,
        ok: false,
        code: 'workbench_missing',
        error: wbError || `LoopX Workbench bundle is not installed on ${alias}.`,
        remediationCommand: LOOPX_INSTALL_COMMAND,
        details,
      };
    }
  }

  const workbenchState = typeof wbStatus?.state === 'string' ? wbStatus.state : undefined;
  const hasWorkbenchDirKey = Object.prototype.hasOwnProperty.call(kv, 'WORKBENCH_DIR');
  if (hasWorkbenchDirKey && !kv.WORKBENCH_DIR && workbenchState !== 'running') {
    return {
      alias,
      ok: false,
      code: 'workbench_missing',
      error: `LoopX Workbench bundle is not installed on ${alias}.`,
      remediationCommand: LOOPX_INSTALL_COMMAND,
      details,
    };
  }

  return {
    alias,
    ok: true,
    details: {
      ...details,
      ...(workbenchState ? { workbenchState } : {}),
    },
  };
}

export async function bootstrapRemoteWorkbenchOverSsh(
  opts: {
    alias: string;
    remotePort: number;
    joinToken: string;
  },
  deps: SshBridgeDeps = {},
): Promise<{ ok: true; state?: string }> {
  const run = deps.runCommand ?? defaultRunSshCommand;
  const hubUrl = `http://127.0.0.1:${opts.remotePort}`;
  const result = await run(
    'ssh',
    ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '--', opts.alias, REMOTE_BOOTSTRAP_SCRIPT],
    { input: `${hubUrl}\n${opts.joinToken}\n`, timeoutMs: 45_000 },
  );

  let parsed: Record<string, unknown> | null = null;
  try {
    const trimmed = result.stdout.trim();
    const start = trimmed.indexOf('{');
    if (start >= 0) parsed = JSON.parse(trimmed.slice(start)) as Record<string, unknown>;
  } catch {
    parsed = null;
  }

  if (result.code !== 0 || (parsed && parsed.ok === false)) {
    const parsedMsg = typeof parsed?.error === 'string' ? parsed.error : '';
    const parsedCode = typeof parsed?.error_code === 'string' ? parsed.error_code : '';
    const detail = parsedMsg || summarizeSshStderr(result.stderr) || summarizeSshStderr(result.stdout);
    const err = new Error(
      detail || `Failed to start LoopX Workbench on ${opts.alias} (exit ${result.code}).`,
    ) as Error & { sshCode?: SshProbeFailure; remediationCommand?: string };
    const structuredFailure = classifyWorkbenchErrorCode(parsedCode);
    const lower = detail.toLowerCase();
    if (structuredFailure === 'workbench_missing') {
      err.sshCode = 'workbench_missing';
      err.remediationCommand = LOOPX_INSTALL_COMMAND;
    } else if (structuredFailure === 'node_too_old') {
      err.sshCode = 'node_too_old';
      err.remediationCommand = NODE_UPGRADE_COMMAND;
    } else if (result.code === 127 || lower.includes('loopx not found')) {
      err.sshCode = 'loopx_missing';
      err.remediationCommand = LOOPX_INSTALL_COMMAND;
    } else if (lower.includes('node.js 24.21.0')) {
      err.sshCode = 'node_too_old';
      err.remediationCommand = NODE_UPGRADE_COMMAND;
    } else if (lower.includes('workbench')) {
      err.sshCode = 'workbench_missing';
      err.remediationCommand = LOOPX_INSTALL_COMMAND;
    } else {
      err.sshCode = classifySshFailure(result.stderr, result.code);
    }
    throw err;
  }

  return {
    ok: true,
    ...(typeof parsed?.state === 'string' ? { state: parsed.state } : {}),
  };
}

/**
 * Supervises one `ssh -N -R 127.0.0.1:<remotePort>:127.0.0.1:<hubPort> -- <alias>` process.
 * Reconnects with exponential backoff after drops or laptop sleep/wake, and terminates cleanly on stop().
 */
export class SshReverseTunnelSupervisor {
  private child: ChildProcess | null = null;
  private retryTimer: NodeJS.Timeout | null = null;
  private readyTimer: NodeJS.Timeout | null = null;
  private stopped = false;
  private delayMs: number;
  private startedAt = 0;
  private stderrBuf = '';
  private snapshot: SshTunnelSnapshot = { state: 'stopped' };
  private readonly spawnFn: typeof nodeSpawn;
  private readonly readyGraceMs: number;
  private readonly baseRetryMs: number;
  private readonly maxRetryMs: number;
  private readyWaiters: Array<{ resolve: () => void; reject: (err: Error) => void }> = [];

  constructor(
    readonly alias: string,
    readonly remotePort: number,
    readonly hubPort: number,
    deps: SshBridgeDeps = {},
  ) {
    this.spawnFn = deps.spawn ?? nodeSpawn;
    this.readyGraceMs = deps.tunnelReadyGraceMs ?? 600;
    this.baseRetryMs = deps.baseRetryMs ?? 1_000;
    this.maxRetryMs = deps.maxRetryMs ?? 30_000;
    this.delayMs = this.baseRetryMs;
  }

  info(): SshTunnelSnapshot {
    return { ...this.snapshot };
  }

  start(): void {
    this.stopped = false;
    if (this.child) return;
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    this.spawnTunnel();
  }

  /** Resolves once the tunnel stays up past the initial forward-bind grace window, or rejects on immediate failure. */
  waitUntilReady(): Promise<void> {
    if (this.snapshot.state === 'connected') return Promise.resolve();
    if (this.snapshot.state === 'error' && !this.child) {
      return Promise.reject(this.buildError());
    }
    return new Promise<void>((resolve, reject) => {
      this.readyWaiters.push({ resolve, reject });
    });
  }

  reconnect(): void {
    if (this.stopped) this.stopped = false;
    this.delayMs = this.baseRetryMs;
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    if (!this.child) this.spawnTunnel();
  }

  stop(): void {
    this.stopped = true;
    if (this.retryTimer) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    if (this.readyTimer) {
      clearTimeout(this.readyTimer);
      this.readyTimer = null;
    }
    const current = this.child;
    this.child = null;
    this.snapshot = { state: 'stopped' };
    this.rejectWaiters(new Error('SSH tunnel stopped'));
    if (current && !current.killed) {
      try {
        current.kill('SIGTERM');
      } catch {
        // already exited
      }
    }
  }

  private spawnTunnel(): void {
    if (this.stopped) return;
    this.stderrBuf = '';
    this.startedAt = Date.now();
    this.snapshot = { state: 'connecting' };

    const args = [
      '-N',
      '-o', 'BatchMode=yes',
      '-o', 'ExitOnForwardFailure=yes',
      '-o', 'ServerAliveInterval=15',
      '-o', 'ServerAliveCountMax=3',
      '-o', 'ConnectTimeout=10',
      '-R', `127.0.0.1:${this.remotePort}:127.0.0.1:${this.hubPort}`,
      '--',
      this.alias,
    ];

    let child: ChildProcess;
    try {
      child = this.spawnFn('ssh', args, { stdio: ['ignore', 'ignore', 'pipe'], env: SSH_COMMAND_ENV });
    } catch (err) {
      const error = err as NodeJS.ErrnoException;
      const code: SshTunnelFailure = error.code === 'ENOENT' ? 'no_ssh' : 'ssh_failed';
      this.snapshot = { state: 'error', code, error: error.message };
      this.rejectWaiters(this.buildError());
      this.scheduleRetry();
      return;
    }

    this.child = child;
    child.stderr?.setEncoding('utf8');
    child.stderr?.on('data', (chunk: string) => {
      if (this.stderrBuf.length < 8192) this.stderrBuf += chunk;
    });

    this.readyTimer = setTimeout(() => {
      this.readyTimer = null;
      if (this.child === child && !this.stopped) {
        this.snapshot = { state: 'connected' };
        this.resolveWaiters();
      }
    }, this.readyGraceMs);
    this.readyTimer.unref?.();

    child.on('error', (err: NodeJS.ErrnoException) => {
      if (this.child !== child) return;
      this.clearReadyTimer();
      this.child = null;
      const code: SshTunnelFailure = err.code === 'ENOENT' ? 'no_ssh' : 'ssh_failed';
      this.snapshot = { state: 'error', code, error: err.message };
      this.rejectWaiters(this.buildError());
      this.scheduleRetry();
    });

    child.on('exit', (exitCode) => {
      if (this.child !== child) return;
      this.clearReadyTimer();
      this.child = null;
      if (this.stopped) return;
      const uptime = Date.now() - this.startedAt;
      if (uptime >= 15_000) this.delayMs = this.baseRetryMs;
      const code = classifySshFailure(this.stderrBuf, exitCode);
      const detail = summarizeSshStderr(this.stderrBuf);
      this.snapshot = {
        state: 'error',
        code,
        error: detail || `SSH reverse tunnel exited (code ${exitCode ?? 'signal'}).`,
      };
      this.rejectWaiters(this.buildError());
      this.scheduleRetry();
    });
  }

  private clearReadyTimer(): void {
    if (this.readyTimer) {
      clearTimeout(this.readyTimer);
      this.readyTimer = null;
    }
  }

  private resolveWaiters(): void {
    const waiters = this.readyWaiters.splice(0);
    for (const waiter of waiters) waiter.resolve();
  }

  private rejectWaiters(err: Error): void {
    const waiters = this.readyWaiters.splice(0);
    for (const waiter of waiters) waiter.reject(err);
  }

  private buildError(): Error & { sshCode?: SshTunnelFailure } {
    const err = new Error(
      this.snapshot.error || `SSH tunnel to ${this.alias} failed.`,
    ) as Error & { sshCode?: SshTunnelFailure };
    err.sshCode = this.snapshot.code ?? 'ssh_failed';
    return err;
  }

  private scheduleRetry(): void {
    if (this.stopped) return;
    const wait = this.delayMs;
    this.delayMs = Math.min(this.delayMs * 2, this.maxRetryMs);
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.spawnTunnel();
    }, wait);
    this.retryTimer.unref?.();
  }
}
