import { execFile } from 'node:child_process';
import { errorHttpStatus, HttpError } from '../errors.js';

export const agentLoginRequired = (label: string): HttpError =>
  new HttpError(409, `${label} is not signed in`, { code: 'agent_login_required' });

/** Native catalog diagnostics only. A timeout, quota denial or bare HTTP 401 is not proof of logout. */
export function modelLoginFailure(error: unknown, label: string): unknown {
  if ((error as { data?: { reason?: string } } | null)?.data?.reason === 'claude_subscription_not_supported') return error;
  const message = error instanceof Error ? error.message : '';
  if (/^(?:Error:\s*|zcode：)?(?:not (?:logged|signed) in\b|(?:authentication|login|sign.in) required\b|please (?:sign|log) in\b|no API key (?:found )?for\b)/im.test(message)) {
    return agentLoginRequired(label);
  }
  return error;
}

export interface RuntimeUpdateDiagnostic {
  status: 'available' | 'current' | 'unavailable';
  installed?: string;
  latest?: string;
  channel?: string;
  source?: string;
  reason?: string;
}

export interface RuntimeDiagnostic {
  protocol: string;
  version: string | null;
  update?: RuntimeUpdateDiagnostic;
}

/** Only a version flag, never a prompt or a login/config mutation. */
export function cliDiagnostic(command: string[], env: Record<string, string>, protocol: string): Promise<RuntimeDiagnostic> {
  const args = command.slice(1).filter(arg => !['app-server', 'agent-server', '--acp', 'acp'].includes(arg));
  return new Promise(resolve => {
    execFile(command[0], [...args, '--version'], { env: { ...process.env, ...env }, timeout: 5000, maxBuffer: 8192 }, (error, stdout) => {
      // Do not put arbitrary CLI output (possibly credentials) in a diagnostic report.
      const version = !error ? stdout.match(/\b\d+\.\d+(?:\.\d+)?(?:[-+][\w.-]+)?\b/)?.[0] ?? null : null;
      resolve({ protocol, version });
    });
  });
}

export function diagnosticFailure(error: unknown): { state: string; message: string } {
  const code = (error as { details?: { code?: unknown } } | null)?.details?.code;
  const message = String(error);
  const status = errorHttpStatus(message, (error as { status?: unknown } | null)?.status);
  if (status === 401 || code === 'agent_login_required' || /unauthori[sz]ed|authentication|not (?:logged|signed) in|sign.?in required|未登录|凭据/i.test(message)) {
    return { state: 'authentication', message: '登录或凭据校验失败，请在该实例的原生 CLI 中检查登录状态。' };
  }
  if (code === 'agent_unsupported' || /method not found|unsupported|protocol|升级|不支持|无效的协议/i.test(message)) {
    return { state: 'unsupported', message: '原生 CLI 的协议或功能不兼容，请检查版本。' };
  }
  if (/timeout|timed out|超时/i.test(message)) return { state: 'timeout', message: '读取超时，请检查该机器上的 CLI 和网络后重试。' };
  return { state: 'failed', message: '模型读取失败，请在该机器的原生 CLI 中检查配置、登录及连接。' };
}

/** Probes have a deadline and always release their own process. Live prompts are never timed out here. */
export async function probeWithDeadline<T>(run: () => Promise<T>, close: () => unknown, timeoutMs = 30000): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const runPromise = run();
  runPromise.catch(() => {});
  try {
    return await Promise.race([runPromise, new Promise<never>((_, reject) => {
      timer = setTimeout(() => { void Promise.resolve().then(() => close()).catch(() => {}); reject(new Error('模型读取超时')); }, timeoutMs);
      timer.unref?.();
    })]);
  } finally { clearTimeout(timer); }
}
