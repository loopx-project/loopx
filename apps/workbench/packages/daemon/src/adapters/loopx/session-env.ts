import { realpathSync } from 'node:fs';
import { isAbsolute, resolve } from 'node:path';

function absolutePath(value: string, base: string): string {
  return isAbsolute(value) ? value : resolve(base, value);
}

function canonicalPath(value: string, base: string): string {
  const absolute = absolutePath(value, base);
  try { return realpathSync(absolute); }
  catch { return absolute; }
}

/**
 * Resolve the LoopX handoff against the daemon's CWD before a session starts.
 * The shim performs its own `cd` inside the session, so leaving a relative CWD or
 * registry here would let two different checkouts silently name different Cores.
 */
export function canonicalLoopxSessionEnvironment(
  env: NodeJS.ProcessEnv,
  daemonCwd: string = process.cwd(),
): NodeJS.ProcessEnv {
  const cwdValue = env.LOOPX_WORKBENCH_LOOPX_CWD;
  const cwd = cwdValue ? canonicalPath(cwdValue, daemonCwd) : undefined;
  const registryValue = env.LOOPX_WORKBENCH_LOOPX_REGISTRY;
  // Without an explicit CWD the shim still resolves a relative registry from the
  // session's own directory. Leave it relative so capability checks fail closed.
  const registry = registryValue && (isAbsolute(registryValue) || cwd)
    ? canonicalPath(registryValue, cwd ?? daemonCwd)
    : undefined;
  const command = env.LOOPX_WORKBENCH_LOOPX_CMD?.trim();
  let normalizedCommand: string | undefined;
  if (command && cwd) {
    const [executable, ...args] = command.split(/\s+/);
    if (executable && /[\\/]/.test(executable) && !isAbsolute(executable)) {
      // Preserve the entry path: virtualenv interpreters are symlinks, and resolving
      // them to the base Python drops the environment's site-packages. Registry and
      // CWD identity above still use physical paths.
      normalizedCommand = [absolutePath(executable, cwd), ...args].join(' ');
    }
  }
  return {
    ...env,
    ...(cwd ? { LOOPX_WORKBENCH_LOOPX_CWD: cwd } : {}),
    ...(registry ? { LOOPX_WORKBENCH_LOOPX_REGISTRY: registry } : {}),
    ...(normalizedCommand ? { LOOPX_WORKBENCH_LOOPX_CMD: normalizedCommand } : {}),
  };
}
