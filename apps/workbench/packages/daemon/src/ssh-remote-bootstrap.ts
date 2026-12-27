import {
  LOOPX_INSTALL_COMMAND,
  NODE_UPGRADE_COMMAND,
  type SshCommandResult,
  type SshBridgeDeps,
  type SshProbeFailure,
} from './ssh-relay-bridge.js';

// Node snippet executed inside REMOTE_BOOTSTRAP_SCRIPT (keep free of single quotes so sh -c / ssh
// single-quoting passes it verbatim without interpolation). Resolves state_dir (preferring the
// running instance state_dir from `loopx workbench status --format json`) and saved launch.json
// envFile using the exact precedence of loopx/control_plane/runtime/workbench.ts:prepareLaunch,
// creates a mode-0600 backup before updating the active env file atomically inside allowed LoopX
// config/state bounds, and fails closed with structured JSON before modifying files or stopping
// the remote instance.
const REMOTE_BOOTSTRAP_ENV_JS = [
  'const fs = require("node:fs");',
  'const os = require("node:os");',
  'const path = require("node:path");',
  'const crypto = require("node:crypto");',
  'const fail = (code, error) => {',
  '  process.stdout.write(JSON.stringify({ ok: false, error_code: code, error }) + "\\n");',
  '  process.exit(2);',
  '};',
  'const stdinLines = fs.readFileSync(0, "utf8").split(/\\r?\\n/);',
  'const hubUrl = stdinLines[0] || "";',
  'const hubToken = stdinLines[1] || "";',
  'if (!hubUrl || !hubToken || /[\\r\\n\\0]/.test(hubUrl) || /[\\r\\n\\0]/.test(hubToken)) {',
  '  fail("ssh_failed", "missing hub credentials on stdin");',
  '}',
  'let statusObj = null;',
  'const rawStatus = process.env.LOOPX_REMOTE_WB_STATUS || "";',
  'if (rawStatus.trim()) {',
  '  try {',
  '    const start = rawStatus.indexOf("{");',
  '    if (start >= 0) {',
  '      const parsed = JSON.parse(rawStatus.slice(start));',
  '      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) statusObj = parsed;',
  '    }',
  '  } catch {}',
  '}',
  'let statusStateDir = "";',
  'if (statusObj && statusObj.state_dir !== undefined && statusObj.state_dir !== null && statusObj.state_dir !== "") {',
  '  if (typeof statusObj.state_dir !== "string" || !statusObj.state_dir.trim() || /[\\r\\n\\0]/.test(statusObj.state_dir) || !path.isAbsolute(statusObj.state_dir)) {',
  '    fail("unsupported_env_file", "Remote workbench status reported an invalid custom state_dir; no files or running services were changed.");',
  '  }',
  '  statusStateDir = path.resolve(statusObj.state_dir);',
  '}',
  'const wasRunning = statusObj && statusObj.state === "running" ? "1" : "0";',
  'const xdgState = process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local/state");',
  'const primaryState = path.join(xdgState, "loopx-workbench");',
  'const legacyState = path.join(xdgState, "loochat-workbench");',
  'const defaultState = !fs.existsSync(primaryState) && fs.existsSync(legacyState) ? legacyState : primaryState;',
  'const stateDir = statusStateDir || path.resolve(process.env.WORKBENCH_STATE_DIR || defaultState);',
  'const savedPath = path.join(stateDir, "launch.json");',
  'let savedEnvFile = "";',
  'let hasLaunch = false;',
  'try {',
  '  fs.lstatSync(savedPath);',
  '  hasLaunch = true;',
  '} catch (err) {',
  '  if (!err || err.code !== "ENOENT") {',
  '    fail("invalid_launch_config", "Remote launch.json could not be inspected; no files or running services were changed.");',
  '  }',
  '}',
  'if (hasLaunch) {',
  '  let parsed;',
  '  try {',
  '    parsed = JSON.parse(fs.readFileSync(savedPath, "utf8"));',
  '  } catch {',
  '    fail("invalid_launch_config", "Remote launch.json is unreadable or malformed; no files or running services were changed.");',
  '  }',
  '  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {',
  '    fail("invalid_launch_config", "Remote launch.json is malformed; no files or running services were changed.");',
  '  }',
  '  if (parsed.envFile !== undefined && parsed.envFile !== null && parsed.envFile !== "") {',
  '    if (typeof parsed.envFile !== "string" || !parsed.envFile.trim() || /[\\r\\n\\0]/.test(parsed.envFile)) {',
  '      fail("unsupported_env_file", "Remote launch.json specifies an invalid envFile path; no files or running services were changed.");',
  '    }',
  '    savedEnvFile = parsed.envFile;',
  '  }',
  '}',
  'const defaultEnvFile = path.resolve(path.join(stateDir, ".env"));',
  'const targetEnvFile = path.resolve(savedEnvFile || defaultEnvFile);',
  'let isCustomEnv = targetEnvFile !== defaultEnvFile;',
  'if (isCustomEnv && fs.existsSync(stateDir)) {',
  '  try {',
  '    const stateRealCheck = fs.realpathSync(stateDir);',
  '    const targetParent = path.dirname(targetEnvFile);',
  '    if (fs.existsSync(targetParent) && fs.realpathSync(targetParent) === stateRealCheck && path.basename(targetEnvFile) === ".env") {',
  '      isCustomEnv = false;',
  '    }',
  '  } catch {}',
  '}',
  'if (!isCustomEnv) {',
  '  fs.mkdirSync(stateDir, { recursive: true, mode: 0o700 });',
  '  try { fs.chmodSync(stateDir, 0o700); } catch {}',
  '} else if (!fs.existsSync(stateDir)) {',
  '  fail("unsupported_env_file", "Remote state directory does not exist for saved custom envFile; no files or running services were changed.");',
  '}',
  'const stateReal = fs.realpathSync(stateDir);',
  'const xdgConfig = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config");',
  'const allowedRoots = [stateReal];',
  'for (const candidate of [',
  '  path.join(xdgConfig, "loopx-workbench"),',
  '  path.join(xdgConfig, "loopx"),',
  '  primaryState,',
  '  legacyState,',
  ']) {',
  '  try {',
  '    if (fs.existsSync(candidate)) allowedRoots.push(fs.realpathSync(candidate));',
  '  } catch {}',
  '}',
  'const within = (p, root) => p === root || p.startsWith(root + path.sep);',
  'const inBounds = (p) => allowedRoots.some((root) => within(p, root));',
  'if (isCustomEnv) {',
  '  let st;',
  '  try {',
  '    st = fs.lstatSync(targetEnvFile);',
  '  } catch {',
  '    fail("unsupported_env_file", "Saved custom --env-file does not exist on the remote host; no files or running services were changed.");',
  '  }',
  '  if (st.isSymbolicLink() || !st.isFile()) {',
  '    fail("unsupported_env_file", "Saved custom --env-file must be a regular non-symlink file; no files or running services were changed.");',
  '  }',
  '  const realTarget = fs.realpathSync(targetEnvFile);',
  '  const realParent = fs.realpathSync(path.dirname(targetEnvFile));',
  '  if (!inBounds(realTarget) || !inBounds(realParent)) {',
  '    fail("unsupported_env_file", "Remote instance uses a custom --env-file outside LoopX config bounds; update that file manually or restart with the default state env file before joining via SSH.");',
  '  }',
  '} else if (fs.existsSync(targetEnvFile)) {',
  '  const st = fs.lstatSync(targetEnvFile);',
  '  if (st.isSymbolicLink() || !st.isFile()) {',
  '    fail("unsupported_env_file", "Remote default .env must be a regular non-symlink file; no files or running services were changed.");',
  '  }',
  '  if (!within(fs.realpathSync(targetEnvFile), stateReal)) {',
  '    fail("unsupported_env_file", "Remote default .env resolves outside the state directory; no files or running services were changed.");',
  '  }',
  '}',
  'const stripKey = /^\\s*(?:export\\s+)?(LOOPX_WORKBENCH_HUB_URL|LOOPX_WORKBENCH_HUB_TOKEN|LOOCHAT_HUB_URL|LOOCHAT_HUB_TOKEN|CALLI_HUB_URL|CALLI_HUB_TOKEN)\\s*=/;',
  'const tokenKey = /^\\s*(?:export\\s+)?(LOOPX_WORKBENCH_TOKEN|LOOCHAT_TOKEN|CALLI_TOKEN)\\s*=\\s*\\S/;',
  'const kept = [];',
  'let hasWbToken = false;',
  'let hadEnv = "0";',
  'let existingRaw = "";',
  'if (fs.existsSync(targetEnvFile)) {',
  '  hadEnv = "1";',
  '  existingRaw = fs.readFileSync(targetEnvFile, "utf8");',
  '  const lines = existingRaw.split(/\\r?\\n/);',
  '  if (lines.length > 0 && lines[lines.length - 1] === "") lines.pop();',
  '  for (const line of lines) {',
  '    if (stripKey.test(line)) continue;',
  '    if (tokenKey.test(line)) hasWbToken = true;',
  '    kept.push(line);',
  '  }',
  '}',
  'if (!hasWbToken) {',
  '  kept.push("LOOPX_WORKBENCH_TOKEN=" + crypto.randomBytes(24).toString("hex"));',
  '}',
  'kept.push("LOOPX_WORKBENCH_HUB_URL=" + hubUrl);',
  'kept.push("LOOPX_WORKBENCH_HUB_TOKEN=" + hubToken);',
  'if (/[\\r\\n\\0]/.test(stateDir) || /[\\r\\n\\0]/.test(targetEnvFile)) {',
  '  fail("unsupported_env_file", "Remote paths contain control characters; no files or running services were changed.");',
  '}',
  'let backupFile = "";',
  'const suffix = process.pid + "." + crypto.randomBytes(6).toString("hex");',
  'const tmpFile = path.join(path.dirname(targetEnvFile), ".env.ssh-join." + suffix + ".tmp");',
  'try {',
  '  if (hadEnv === "1") {',
  '    backupFile = path.join(path.dirname(targetEnvFile), ".env.ssh-join-backup." + suffix + ".tmp");',
  '    fs.writeFileSync(backupFile, existingRaw, { mode: 0o600, flag: "wx" });',
  '    fs.chmodSync(backupFile, 0o600);',
  '  }',
  '  fs.writeFileSync(tmpFile, kept.join("\\n") + "\\n", { mode: 0o600, flag: "wx" });',
  '  fs.chmodSync(tmpFile, 0o600);',
  '  fs.renameSync(tmpFile, targetEnvFile);',
  '} catch (err) {',
  '  try { fs.rmSync(tmpFile, { force: true }); } catch {}',
  '  if (backupFile) { try { fs.rmSync(backupFile, { force: true }); } catch {} }',
  '  fail("ssh_failed", "Failed to write remote env file: " + (err && err.message ? err.message : String(err)));',
  '}',
  'process.stdout.write([stateDir, targetEnvFile, backupFile, hadEnv, wasRunning].join("\\n") + "\\n");',
].join('\n');

// Helper checking whether start stdout JSON explicitly reported ok:false (no single quotes).
const REMOTE_START_OK_JS = [
  'const raw = process.env.LOOPX_REMOTE_START_OUT || "";',
  'const start = raw.indexOf("{");',
  'if (start >= 0) {',
  '  try {',
  '    const parsed = JSON.parse(raw.slice(start));',
  '    if (parsed && typeof parsed === "object" && !Array.isArray(parsed) && parsed.ok === false) process.exit(1);',
  '  } catch {}',
  '}',
].join('\n');

// Secure remote bootstrap script: reads HUB_URL and HUB_TOKEN from stdin (never argv),
// honors the running instance state_dir from `loopx workbench status --format json`,
// preserves existing settings with mode 0600, rejects unsupported custom paths before changing
// files or stopping the remote instance, and rolls back the env file (plus restarts the previous
// instance if it was running) whenever `workbench start` fails.
export const REMOTE_BOOTSTRAP_SCRIPT = [
  'set -eu',
  'umask 077',
  'PATH="$HOME/.local/bin:$PATH"',
  'if [ -d "$HOME/.nvm/versions/node" ]; then',
  '  for d in $(ls -1d "$HOME/.nvm/versions/node"/v* 2>/dev/null | sort -rV); do',
  '    [ -x "$d/bin/node" ] && PATH="$d/bin:$PATH" && break',
  '  done',
  'fi',
  'export PATH',
  'bin="$HOME/.local/bin/loopx"',
  '[ -x "$bin" ] || bin="$(command -v loopx 2>/dev/null || true)"',
  '[ -n "$bin" ] || { echo "loopx not found on remote" >&2; exit 127; }',
  'command -v node >/dev/null 2>&1 || { printf "%s\\n" \'{"ok":false,"error_code":"node_too_old","error":"Node.js 24.21.0 or newer is required on remote."}\'; exit 2; }',
  'LOOPX_REMOTE_WB_STATUS="$("$bin" workbench status --format json 2>/dev/null || true)"',
  'export LOOPX_REMOTE_WB_STATUS',
  `meta="$(node -e '${REMOTE_BOOTSTRAP_ENV_JS}')" || { status=$?; [ -n "\${meta:-}" ] && printf "%s\\n" "$meta"; exit "$status"; }`,
  'state_dir="$(printf "%s\\n" "$meta" | sed -n "1p")"',
  'target_env_file="$(printf "%s\\n" "$meta" | sed -n "2p")"',
  'backup_file="$(printf "%s\\n" "$meta" | sed -n "3p")"',
  'had_env="$(printf "%s\\n" "$meta" | sed -n "4p")"',
  'was_running="$(printf "%s\\n" "$meta" | sed -n "5p")"',
  'rollback_remote() {',
  '  if [ "$had_env" = "1" ] && [ -n "$backup_file" ] && [ -f "$backup_file" ]; then',
  '    mv -f "$backup_file" "$target_env_file" 2>/dev/null || true',
  '  elif [ "$had_env" = "0" ] && [ -n "$target_env_file" ]; then',
  '    rm -f "$target_env_file" 2>/dev/null || true',
  '  fi',
  '  if [ "$was_running" = "1" ]; then',
  '    "$bin" workbench start --with-core --state-dir "$state_dir" >/dev/null 2>&1 || true',
  '  fi',
  '}',
  'if [ "$was_running" = "1" ]; then',
  '  "$bin" workbench stop --state-dir "$state_dir" >/dev/null 2>&1 || true',
  'fi',
  'start_rc=0',
  'start_out="$("$bin" workbench start --with-core --state-dir "$state_dir" --format json)" || start_rc=$?',
  'start_ok=1',
  'if [ "$start_rc" -ne 0 ]; then',
  '  start_ok=0',
  'else',
  '  LOOPX_REMOTE_START_OUT="$start_out"',
  '  export LOOPX_REMOTE_START_OUT',
  `  node -e '${REMOTE_START_OK_JS}' || start_ok=0`,
  'fi',
  'if [ "$start_ok" -eq 0 ]; then',
  '  rollback_remote',
  '  [ -n "$start_out" ] && printf "%s\\n" "$start_out"',
  '  [ "$start_rc" -ne 0 ] && exit "$start_rc" || exit 1',
  'fi',
  '[ -n "$backup_file" ] && rm -f "$backup_file" 2>/dev/null || true',
  '[ -n "$start_out" ] && printf "%s\\n" "$start_out"',
].join('\n');

export function classifyWorkbenchErrorCode(code: string): 'workbench_missing' | 'node_too_old' | null {
  if (code === 'workbench_not_installed' || code === 'workbench_build_required') {
    return 'workbench_missing';
  }
  if (code === 'node_unsupported' || code === 'node_too_old' || code === 'unsupported_node') {
    return 'node_too_old';
  }
  return null;
}

export async function bootstrapRemoteWorkbenchOverSsh(
  opts: {
    alias: string;
    remotePort: number;
    joinToken: string;
  },
  deps: SshBridgeDeps,
  helpers: {
    runCommand: (cmd: string, args: string[], opts?: { input?: string; timeoutMs?: number }) => Promise<SshCommandResult>;
    summarizeStderr: (stderr: string) => string;
    classifySshFailure: (stderr: string, code: number) => SshProbeFailure;
  },
): Promise<{ ok: true; state?: string }> {
  const run = deps.runCommand ?? helpers.runCommand;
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
    const detail = parsedMsg || helpers.summarizeStderr(result.stderr) || helpers.summarizeStderr(result.stdout);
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
    } else if (parsedCode === 'unsupported_env_file') {
      err.sshCode = 'unsupported_env_file';
    } else if (parsedCode) {
      err.sshCode = helpers.classifySshFailure(result.stderr, result.code);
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
      err.sshCode = helpers.classifySshFailure(result.stderr, result.code);
    }
    throw err;
  }

  const state = typeof parsed?.state === 'string' ? parsed.state : undefined;
  return { ok: true, ...(state ? { state } : {}) };
}
