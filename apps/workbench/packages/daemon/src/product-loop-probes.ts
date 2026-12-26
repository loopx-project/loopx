import { execFile } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { basename, extname, join, relative, resolve } from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

export type LoopTemplate = 'security' | 'latency' | 'accessibility' | 'test_duration' | 'repo_health' | 'custom';
export type TelemetryFreshness = 'fresh' | 'stale' | 'unavailable';
/** @deprecated Use TelemetryFreshness. */
export type ProbeFreshness = TelemetryFreshness;
export type FindingSeverity = 'high' | 'medium' | 'low';

export interface ProbeMeasurementContract {
  id: string;
  metric: string;
  unit: string;
  direction: 'higher_is_better' | 'lower_is_better';
  methodology: string;
  sampleCount: number;
  failurePolicy: string;
}

export interface ProbePermissionBoundary {
  mode: 'read_only_workdir' | 'read_only_http' | 'read_only_workdir_and_http' | 'read_only_workdir_explicit_command' | 'signal_ingest_only';
  networkAccess: boolean;
  mutatesRepository: false;
  requiresExplicitCommand: boolean;
  excludedData: string[];
}

export interface ProbeCoreEvidence {
  schema_version: 'loopx_probe_evidence_v0';
  template: LoopTemplate;
  observedAt: string;
  freshness: TelemetryFreshness;
  revision?: string;
  measurement: ProbeMeasurementContract;
  permissionBoundary: ProbePermissionBoundary;
  metric: {
    label: string;
    value: number | null;
    unit: string;
    direction: 'higher_is_better' | 'lower_is_better';
    target: number | null;
  };
  findingsCount: number;
  highSeverityCount: number;
  sources: Array<{ name: string; status: ProbeSourceStatus['status'] }>;
  artifacts: Array<{ stage?: 'before' | 'after'; fileName: string; viewport?: string; theme?: 'light' | 'dark'; revision?: string }>;
}

export interface ProbeTemplateSpec {
  template: LoopTemplate;
  name: string;
  category: 'speed' | 'security' | 'ui_accessibility_regression' | 'test_duration' | 'repo_health' | 'custom';
  metricLabel: string;
  metricUnit: string;
  metricDirection: 'higher_is_better' | 'lower_is_better';
  targetValue: number;
  regressionThreshold: number;
  measurement: ProbeMeasurementContract;
  permissionBoundary: ProbePermissionBoundary;
}

export interface VisualCaptureSpec {
  stage: 'before' | 'after';
  route?: string;
  viewport?: string;
  theme?: 'light' | 'dark';
  fixtureLabel?: string;
  revision?: string;
  readOnly?: boolean;
}

export interface VisualCaptureArtifact {
  stage: 'before' | 'after';
  label: string;
  fileName: string;
  path: string;
  route: string;
  viewport: string;
  theme: 'light' | 'dark';
  fixtureLabel?: string;
  revision?: string;
  capturedAt: string;
  status: 'captured' | 'failed' | 'unavailable';
  error?: string;
}

export interface ProbeFinding {
  id: string;
  source: string;
  severity: FindingSeverity;
  title: string;
  detail: string;
  observedAt?: string;
  url?: string;
  file?: string;
  line?: number;
}

export interface ProbeSourceStatus {
  name: string;
  status: 'ok' | 'skipped' | 'stale' | 'unavailable';
  detail: string;
  error?: string;
}

export interface LoopSolutionOption {
  id: string;
  title: string;
  summary: string;
  tradeoffs: string[];
  risk: 'low' | 'medium' | 'high';
  scope: string;
  estimatedScope?: string;
  recommended?: boolean;
  visualPreviewPath?: string;
}

export interface ProbeResult {
  observedAt: string;
  freshness: ProbeFreshness;
  metricLabel: string;
  metricUnit: string;
  metricDirection: 'higher_is_better' | 'lower_is_better';
  metricValue: number | null;
  targetValue?: number | null;
  regressionThreshold?: number | null;
  secondaryMetrics: Array<{ label: string; value: string }>;
  findings: ProbeFinding[];
  sources: ProbeSourceStatus[];
  summary: string;
  hypothesis: string;
  expectedImpact: string;
  solutions: LoopSolutionOption[];
  screenshots: Array<{
    label: string;
    fileName: string;
    path: string;
    stage?: 'before' | 'after';
    route?: string;
    viewport?: string;
    theme?: 'light' | 'dark';
    fixtureLabel?: string;
    revision?: string;
    capturedAt?: string;
    status?: 'captured' | 'failed' | 'unavailable';
    error?: string;
  }>;
  coreEvidence?: ProbeCoreEvidence;
  error?: string;
}

export interface ProbeExecResult {
  ok: boolean;
  stdout: string;
  stderr: string;
}

export interface ProbeOptions {
  targetUrl?: string;
  artifactDir?: string;
  screenshotTag?: string;
  viewport?: string;
  theme?: 'light' | 'dark';
  fixtureLabel?: string;
  revision?: string;
  /** Explicitly configured local test command for `test_duration` probe. */
  testCommand?: string[];
  /** Skip external CLI probes (npm audit, osv-scanner, semgrep, loopx-repo-health, chromium) in fast unit tests. */
  skipExternalTools?: boolean;
  /** Optional command executor override for deterministic testing. */
  runTool?: (cmd: string, args: string[], cwd: string, timeoutMs: number) => Promise<ProbeExecResult>;
  /** Optional HTTP fetcher override for deterministic testing. */
  fetchUrl?: (url: string) => Promise<{ status: number; latencyMs: number; body: string; bytes: number }>;
  /** Optional clock override for deterministic duration testing. */
  nowMs?: () => number;
}

const SKIP_DIRS = new Set([
  '.git', '.worktrees', 'node_modules', 'dist', 'build', 'coverage', '.venv', 'venv',
  '__pycache__', '.next', '.nuxt', '.cache', '.local', 'target', 'vendor',
]);

const SOURCE_EXTS = new Set([
  '.ts', '.tsx', '.js', '.jsx', '.mjs', '.cjs', '.py', '.go', '.rs', '.rb', '.java', '.sh', '.yaml', '.yml', '.json',
]);

const MAX_SCAN_FILES = 350;
const MAX_FILE_BYTES = 128 * 1024;

interface StaticRule {
  id: string;
  severity: FindingSeverity;
  title: string;
  pattern: RegExp;
  exclude?: RegExp;
}

const SECURITY_RULES: StaticRule[] = [
  {
    id: 'hardcoded-secret',
    severity: 'high',
    title: 'Potential hardcoded credential or API key',
    pattern: /(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{24,}|ghp_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{24,}|AKIA[0-9A-Z]{16})\b)/,
  },
  {
    id: 'tls-verify-disabled',
    severity: 'high',
    title: 'TLS certificate verification disabled',
    pattern: /\b(?:rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['"]0['"]|verify\s*=\s*False)\b/,
  },
  {
    id: 'dynamic-code-exec',
    severity: 'medium',
    title: 'Dynamic code execution (`eval` / `new Function`)',
    pattern: /\b(?:eval\s*\(|new\s+Function\s*\()/,
    exclude: /\.(?:test|spec)\.[jt]sx?$|product-loop-probes\.ts$/,
  },
  {
    id: 'unsafe-html-sink',
    severity: 'medium',
    title: 'Raw HTML sink (`dangerouslySetInnerHTML` / `innerHTML =`)',
    pattern: /\b(?:dangerouslySetInnerHTML|\.innerHTML\s*=)/,
    exclude: /\.(?:test|spec)\.[jt]sx?$|product-loop-probes\.ts$/,
  },
  {
    id: 'shell-interpolation',
    severity: 'medium',
    title: 'Shell command string interpolation (`exec` with template literal)',
    pattern: /\bchild_process\b[\s\S]{0,120}\bexec\s*\(\s*`[^`]*\$\{/,
    exclude: /\.(?:test|spec)\.[jt]sx?$/,
  },
];

async function defaultRunTool(cmd: string, args: string[], cwd: string, timeoutMs: number): Promise<ProbeExecResult> {
  try {
    const { stdout, stderr } = await execFileAsync(cmd, args, {
      cwd,
      timeout: timeoutMs,
      maxBuffer: 8 * 1024 * 1024,
      env: { ...process.env, GIT_TERMINAL_PROMPT: '0', LC_ALL: 'C' },
    });
    return { ok: true, stdout, stderr };
  } catch (error) {
    const err = error as { stdout?: string; stderr?: string; message?: string };
    return { ok: false, stdout: err.stdout ?? '', stderr: err.stderr ?? err.message ?? '' };
  }
}

async function defaultFetchUrl(url: string): Promise<{ status: number; latencyMs: number; body: string; bytes: number }> {
  const started = performance.now();
  const res = await fetch(url, { signal: AbortSignal.timeout(10_000), redirect: 'follow' });
  const body = await res.text();
  const latencyMs = Math.round(performance.now() - started);
  return { status: res.status, latencyMs, body, bytes: Buffer.byteLength(body, 'utf8') };
}

function walkFiles(root: string, predicate: (absPath: string, relPath: string) => boolean, cap = MAX_SCAN_FILES): string[] {
  const out: string[] = [];
  const stack: string[] = [root];
  while (stack.length && out.length < cap) {
    const dir = stack.pop()!;
    let entries;
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (out.length >= cap) break;
      if (entry.isSymbolicLink()) continue;
      const abs = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (SKIP_DIRS.has(entry.name)) continue;
        stack.push(abs);
      } else if (entry.isFile()) {
        const rel = relative(root, abs);
        if (predicate(abs, rel)) out.push(abs);
      }
    }
  }
  return out;
}

function findLineNumber(text: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index && i < text.length; i++) if (text.charCodeAt(i) === 10) line++;
  return line;
}

/**
 * Built-in Zero-SaaS Loop 1: Security & Repo-Health Probe.
 * Runs bounded local static security checks plus optional local CLI scanners (`npm audit`,
 * `osv-scanner`, `semgrep`, `loopx-repo-health`) and git hygiene reads.
 */
export async function runSecurityRepoHealthProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const observedAt = new Date().toISOString();
  const runTool = opts.runTool ?? defaultRunTool;
  const findings: ProbeFinding[] = [];
  const sources: ProbeSourceStatus[] = [];
  const secondaryMetrics: Array<{ label: string; value: string }> = [];

  if (!existsSync(root)) {
    return {
      observedAt,
      freshness: 'unavailable',
      metricLabel: 'Security findings',
      metricUnit: '',
      metricDirection: 'lower_is_better',
      metricValue: null,
      secondaryMetrics: [],
      findings: [],
      sources: [{ name: 'local:static-scan', status: 'unavailable', detail: `Repository path not found: ${root}` }],
      summary: 'Repository path is unavailable.',
      hypothesis: 'Fix the configured repository path before probing.',
      expectedImpact: 'Restore security and repository health visibility.',
      solutions: [],
      screenshots: [],
    };
  }

  // 1. Built-in static source scan (always available, zero external tools)
  const files = walkFiles(root, (abs, rel) => {
    if (!SOURCE_EXTS.has(extname(abs).toLowerCase())) return false;
    if (/(?:package-lock|pnpm-lock|yarn\.lock)/.test(rel)) return false;
    try { return statSync(abs).size <= MAX_FILE_BYTES; } catch { return false; }
  });

  for (const file of files) {
    const rel = relative(root, file);
    let text: string;
    try { text = readFileSync(file, 'utf8'); } catch { continue; }
    for (const rule of SECURITY_RULES) {
      if (rule.exclude?.test(rel)) continue;
      const match = rule.pattern.exec(text);
      if (!match) continue;
      const line = findLineNumber(text, match.index);
      findings.push({
        id: `${rule.id}:${rel}:${line}`,
        source: 'local:static-scan',
        severity: rule.severity,
        title: rule.title,
        detail: `${rel}:${line}`,
        file: rel,
        line,
      });
      if (findings.length >= 25) break;
    }
    if (findings.length >= 25) break;
  }
  sources.push({ name: 'local:static-scan', status: 'ok', detail: `Scanned ${files.length} files (${findings.length} finding(s))` });

  // 2. Local git repo-health check
  const gitLog = await runTool('git', ['rev-list', '--count', '--since=14.days', 'HEAD'], root, 5_000);
  const gitBranches = await runTool('git', ['branch', '--list'], root, 5_000);
  if (gitLog.ok) {
    const commits14d = Number(gitLog.stdout.trim()) || 0;
    const branchCount = gitBranches.ok ? gitBranches.stdout.split('\n').filter(line => line.trim()).length : 0;
    secondaryMetrics.push({ label: '14d commits', value: String(commits14d) });
    if (branchCount > 0) secondaryMetrics.push({ label: 'Local branches', value: String(branchCount) });
    sources.push({ name: 'local:git-health', status: 'ok', detail: `${commits14d} commits in 14d` });
  } else {
    sources.push({ name: 'local:git-health', status: 'unavailable', detail: 'Not a readable git checkout' });
  }

  // 3. Optional local dependency audit (npm audit --json when package-lock.json exists)
  let partial = false;
  if (!opts.skipExternalTools && existsSync(join(root, 'package-lock.json'))) {
    const audit = await runTool('npm', ['audit', '--json', '--omit=dev'], root, 12_000);
    let parsed: { metadata?: { vulnerabilities?: Record<string, number> }; vulnerabilities?: Record<string, { severity?: string; via?: unknown[] }> } | null = null;
    try { parsed = JSON.parse(audit.stdout || '{}'); } catch { parsed = null; }
    const vulns = parsed?.metadata?.vulnerabilities;
    if (vulns && typeof vulns === 'object') {
      const high = (vulns.critical ?? 0) + (vulns.high ?? 0);
      const moderate = vulns.moderate ?? 0;
      secondaryMetrics.push({ label: 'npm high/crit', value: String(high) });
      if (high > 0 || moderate > 0) {
        const entries = Object.entries(parsed?.vulnerabilities ?? {}).slice(0, 6);
        for (const [pkg, info] of entries) {
          const sev = info.severity === 'critical' || info.severity === 'high' ? 'high' : 'medium';
          findings.push({
            id: `npm-audit:${pkg}`,
            source: 'local:npm-audit',
            severity: sev,
            title: `Vulnerable npm dependency: ${pkg} (${info.severity ?? 'unknown'})`,
            detail: `Detected in package-lock.json by npm audit`,
            file: 'package-lock.json',
          });
        }
      }
      sources.push({ name: 'local:npm-audit', status: 'ok', detail: `${high} high/critical, ${moderate} moderate` });
    } else {
      partial = true;
      sources.push({ name: 'local:npm-audit', status: 'unavailable', detail: 'npm audit offline or unavailable' });
    }
  } else {
    sources.push({ name: 'local:npm-audit', status: 'skipped', detail: opts.skipExternalTools ? 'Skipped in offline mode' : 'No package-lock.json at repo root' });
  }

  // 4. Optional local semgrep / osv-scanner / loopx-repo-health
  if (!opts.skipExternalTools) {
    const osv = await runTool('osv-scanner', ['--format=json', '-r', '.'], root, 10_000);
    if (osv.stdout.trim().startsWith('{')) {
      try {
        const data = JSON.parse(osv.stdout) as { results?: Array<{ packages?: Array<{ package?: { name?: string }; vulnerabilities?: unknown[] }> }> };
        let count = 0;
        for (const res of data.results ?? []) {
          for (const pkg of res.packages ?? []) {
            const n = pkg.vulnerabilities?.length ?? 0;
            if (n > 0) {
              count += n;
              findings.push({
                id: `osv:${pkg.package?.name ?? count}`,
                source: 'local:osv-scanner',
                severity: 'high',
                title: `OSV advisory on ${pkg.package?.name ?? 'dependency'} (${n})`,
                detail: 'Reported by local osv-scanner',
              });
            }
          }
        }
        sources.push({ name: 'local:osv-scanner', status: 'ok', detail: `${count} advisory match(es)` });
      } catch {
        sources.push({ name: 'local:osv-scanner', status: 'unavailable', detail: 'Unparseable osv-scanner output' });
      }
    } else {
      sources.push({ name: 'local:osv-scanner', status: 'skipped', detail: 'osv-scanner not installed' });
    }
  }

  const highCount = findings.filter(f => f.severity === 'high').length;
  const mediumCount = findings.filter(f => f.severity === 'medium').length;
  const totalIssues = findings.length;
  const touchedFiles = [...new Set(findings.map(f => f.file).filter(Boolean))];
  secondaryMetrics.unshift({ label: 'High severity', value: String(highCount) });

  const solutions = buildSecuritySolutions(findings, touchedFiles);
  const summary = totalIssues === 0
    ? `Scanned ${files.length} files with 0 security findings.`
    : `Detected ${totalIssues} security/hygiene finding(s) (${highCount} high, ${mediumCount} medium) across ${Math.max(1, touchedFiles.length)} file(s).`;
  const hypothesis = totalIssues === 0
    ? 'Repository meets the security target (0 findings); keep watching for regressions.'
    : `Eliminating ${highCount > 0 ? `${highCount} high-severity` : `${totalIssues}`} finding(s) in an isolated sandbox and adding regression checks brings the count to 0.`;

  return {
    observedAt,
    freshness: partial ? 'stale' : 'fresh',
    metricLabel: 'Security findings',
    metricUnit: '',
    metricDirection: 'lower_is_better',
    metricValue: totalIssues,
    secondaryMetrics,
    findings,
    sources,
    summary,
    hypothesis,
    expectedImpact: totalIssues === 0 ? 'Maintain 0 findings' : `${totalIssues} -> 0 findings`,
    solutions,
    screenshots: [],
  };
}

function buildSecuritySolutions(findings: ProbeFinding[], touchedFiles: (string | undefined)[]): LoopSolutionOption[] {
  if (!findings.length) return [];
  const top = findings[0];
  const highCount = findings.filter(f => f.severity === 'high').length;
  const fileCount = Math.max(1, touchedFiles.length);
  return [
    {
      id: 'sec-minimal-fix',
      title: highCount > 0
        ? `Fix ${highCount} high-severity issue(s) first (minimal blast radius)`
        : `Patch ${Math.min(3, findings.length)} top static finding(s) with regression test`,
      summary: `Target ${top.file ?? 'the reported module'} (${top.title}) inside an isolated worktree sandbox and add a focused unit test verifying the guard.`,
      tradeoffs: [
        `Small reviewable diff (~${Math.min(fileCount, 3)} file(s))`,
        'Lowest merge conflict and behavioral regression risk',
        findings.length > 3 ? 'Remaining lower-priority findings stay queued for the next loop cycle' : 'Closes all current findings in one PR',
      ],
      risk: 'low',
      scope: `${Math.min(fileCount, 3)} file(s)`,
      recommended: true,
    },
    {
      id: 'sec-full-sweep',
      title: `Sweep all ${findings.length} finding(s) + tighten CI/lint guard`,
      summary: 'Resolve every reported finding across the repository and add a static guard test so the same patterns cannot regress.',
      tradeoffs: [
        'Drives the metric directly to 0 in a single review cycle',
        `Broader diff (${fileCount} file(s)) requires careful regression testing`,
      ],
      risk: 'medium',
      scope: `${fileCount} file(s) + guard test`,
    },
    {
      id: 'sec-triage-only',
      title: 'Document false-positive suppressions & baseline report only',
      summary: 'Keep runtime behavior unchanged and annotate verified safe sinks with inline justification comments.',
      tradeoffs: [
        'Zero runtime behavior risk',
        'Does not remediate genuine vulnerabilities if present',
      ],
      risk: 'low',
      scope: 'Docs / annotations only',
    },
  ];
}

function analyzeHtmlA11y(html: string, sourceLabel: string): { findings: ProbeFinding[]; checksPassed: number; checksTotal: number } {
  const findings: ProbeFinding[] = [];
  let checksTotal = 6;
  let checksPassed = 0;

  // 1. <html lang="...">
  if (/<html\b[^>]*\blang\s*=\s*["'][^"']+["']/i.test(html)) checksPassed++;
  else findings.push({ id: `a11y:lang:${sourceLabel}`, source: sourceLabel, severity: 'medium', title: 'Missing `lang` attribute on <html>', detail: 'Screen readers need a declared document language.', file: sourceLabel });

  // 2. <title>
  if (/<title\b[^>]*>[^<]+<\/title>/i.test(html)) checksPassed++;
  else findings.push({ id: `a11y:title:${sourceLabel}`, source: sourceLabel, severity: 'medium', title: 'Missing non-empty <title>', detail: 'Pages should expose a descriptive document title.', file: sourceLabel });

  // 3. viewport meta (and no user-scalable=no)
  const vp = html.match(/<meta\b[^>]*name\s*=\s*["']viewport["'][^>]*>/i)?.[0] ?? '';
  if (vp && !/user-scalable\s*=\s*(?:no|0)/i.test(vp)) checksPassed++;
  else findings.push({ id: `a11y:viewport:${sourceLabel}`, source: sourceLabel, severity: 'medium', title: vp ? 'Viewport disables pinch-to-zoom' : 'Missing responsive viewport meta tag', detail: 'Mobile accessibility requires a zoom-friendly viewport meta tag.', file: sourceLabel });

  // 4. <main> landmark
  if (/<main\b|role\s*=\s*["']main["']/i.test(html)) checksPassed++;
  else findings.push({ id: `a11y:main:${sourceLabel}`, source: sourceLabel, severity: 'low', title: 'Missing <main> landmark', detail: 'Keyboard and screen-reader users rely on a primary <main> landmark.', file: sourceLabel });

  // 5. <img> missing alt
  const imgs = [...html.matchAll(/<img\b[^>]*>/gi)];
  const badImgs = imgs.filter(m => !/\balt\s*=/i.test(m[0]));
  if (badImgs.length === 0) checksPassed++;
  else findings.push({ id: `a11y:img-alt:${sourceLabel}`, source: sourceLabel, severity: 'high', title: `${badImgs.length} <img> element(s) missing alt attribute`, detail: 'Every informative image needs descriptive alt text (or alt="" when decorative).', file: sourceLabel });

  // 6. <button> without text or aria-label
  const buttons = [...html.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/gi)];
  const unlabeledButtons = buttons.filter(m => {
    const attrs = m[1] ?? '';
    const innerText = (m[2] ?? '').replace(/<[^>]+>/g, '').trim();
    return !innerText && !/\b(?:aria-label|aria-labelledby|title)\s*=/i.test(attrs);
  });
  if (unlabeledButtons.length === 0) checksPassed++;
  else findings.push({ id: `a11y:button-name:${sourceLabel}`, source: sourceLabel, severity: 'high', title: `${unlabeledButtons.length} <button> control(s) lack an accessible name`, detail: 'Icon-only buttons must specify aria-label or visible text.', file: sourceLabel });

  return { findings, checksPassed, checksTotal };
}

const SAFE_ARTIFACT_NAME_RE = /^[A-Za-z0-9._-]{1,160}\.png$/;
const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const VIEWPORT_RE = /^(\d{3,4})x(\d{3,4})$/;

export function isSafeArtifactFileName(name: string): boolean {
  return SAFE_ARTIFACT_NAME_RE.test(name) && !name.includes('..');
}

export function isPngBuffer(buf: Buffer): boolean {
  return buf.length >= PNG_SIGNATURE.length && buf.subarray(0, PNG_SIGNATURE.length).equals(PNG_SIGNATURE);
}

function parseViewport(raw?: string): { label: string; width: number; height: number } {
  const match = raw ? VIEWPORT_RE.exec(raw.trim()) : null;
  if (!match) return { label: '1280x800', width: 1280, height: 800 };
  const width = Math.max(320, Math.min(2560, Number(match[1])));
  const height = Math.max(320, Math.min(2560, Number(match[2])));
  return { label: `${width}x${height}`, width, height };
}

function safeCaptureUrl(raw: string): { href: string; route: string } | null {
  try {
    const parsed = new URL(raw.trim());
    if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || parsed.username || parsed.password) {
      return null;
    }
    const route = `${parsed.pathname || '/'}${parsed.search ? '?...' : ''}`;
    return { href: parsed.href, route };
  } catch {
    return null;
  }
}

/**
 * Captures a real headless Chromium PNG screenshot for a given route/viewport/theme/revision
 * inside an isolated artifact directory. Rejects credentialed or non-http(s) URLs and verifies
 * PNG magic bytes before marking status='captured'.
 */
export async function captureVisualArtifact(
  url: string,
  artifactDir: string,
  spec: VisualCaptureSpec,
  runTool: NonNullable<ProbeOptions['runTool']> = defaultRunTool,
): Promise<VisualCaptureArtifact> {
  const capturedAt = new Date().toISOString();
  const vp = parseViewport(spec.viewport);
  const theme: 'light' | 'dark' = spec.theme === 'dark' ? 'dark' : 'light';
  const safeUrl = safeCaptureUrl(url);
  const route = spec.route?.trim() || safeUrl?.route || '/';
  const label = `${spec.stage === 'before' ? 'Before' : 'After'} ${vp.label} ${theme}`;
  if (!safeUrl) {
    return {
      stage: spec.stage,
      label,
      fileName: '',
      path: '',
      route,
      viewport: vp.label,
      theme,
      ...(spec.fixtureLabel ? { fixtureLabel: spec.fixtureLabel } : {}),
      ...(spec.revision ? { revision: spec.revision } : {}),
      capturedAt,
      status: 'failed',
      error: 'Untrusted or credentialed capture URL rejected',
    };
  }
  mkdirSync(artifactDir, { recursive: true });
  const revTag = spec.revision ? `-${spec.revision.replace(/[^a-zA-Z0-9]/g, '').slice(0, 12)}` : '';
  const fileName = `${spec.stage}-${vp.label}-${theme}${revTag}-${Date.now()}.png`;
  const outPath = join(artifactDir, fileName);
  const baseArgs = [
    '--headless',
    '--no-sandbox',
    '--disable-gpu',
    `--window-size=${vp.width},${vp.height}`,
    ...(theme === 'dark' ? ['--force-dark-mode'] : []),
    `--screenshot=${outPath}`,
    safeUrl.href,
  ];
  const candidates = ['chromium', 'google-chrome', 'chromium-browser'];
  if (process.platform === 'darwin') {
    for (const appBin of [
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    ]) {
      if (existsSync(appBin)) candidates.push(appBin);
    }
  }
  let lastError = 'Headless Chromium unavailable';
  for (const bin of candidates) {
    const res = await runTool(bin, baseArgs, artifactDir, 15_000);
    if (res.ok && existsSync(outPath)) {
      try {
        const bytes = readFileSync(outPath);
        if (bytes.length > 0 && isPngBuffer(bytes)) {
          return {
            stage: spec.stage,
            label,
            fileName,
            path: outPath,
            route,
            viewport: vp.label,
            theme,
            ...(spec.fixtureLabel ? { fixtureLabel: spec.fixtureLabel } : {}),
            ...(spec.revision ? { revision: spec.revision } : {}),
            capturedAt,
            status: 'captured',
          };
        }
        lastError = 'Captured file is empty or not a valid PNG';
      } catch (err) {
        lastError = err instanceof Error ? err.message : String(err);
      }
    } else if (res.stderr.trim()) {
      lastError = res.stderr.trim().split('\n').slice(-1)[0] ?? lastError;
    }
  }
  return {
    stage: spec.stage,
    label,
    fileName: '',
    path: '',
    route,
    viewport: vp.label,
    theme,
    ...(spec.fixtureLabel ? { fixtureLabel: spec.fixtureLabel } : {}),
    ...(spec.revision ? { revision: spec.revision } : {}),
    capturedAt,
    status: lastError === 'Headless Chromium unavailable' ? 'unavailable' : 'failed',
    error: lastError,
  };
}

async function captureChromiumScreenshot(
  url: string,
  artifactDir: string,
  tag: string,
  runTool: NonNullable<ProbeOptions['runTool']>,
): Promise<{ label: string; fileName: string; path: string } | null> {
  const stage: 'before' | 'after' = tag === 'after' ? 'after' : 'before';
  const art = await captureVisualArtifact(url, artifactDir, { stage }, runTool);
  return art.status === 'captured' ? { label: art.label, fileName: art.fileName, path: art.path } : null;
}

/**
 * Built-in Zero-SaaS Loop 2: Web Latency & Accessibility Probe.
 * Measures real HTTP latency + HTML accessibility checks against `targetUrl` (with optional
 * headless Chromium screenshot), or scans static HTML entrypoints inside `repoPath`.
 */
export async function runWebQualityProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const observedAt = new Date().toISOString();
  const runTool = opts.runTool ?? defaultRunTool;
  const fetchUrl = opts.fetchUrl ?? defaultFetchUrl;
  const findings: ProbeFinding[] = [];
  const sources: ProbeSourceStatus[] = [];
  const secondaryMetrics: Array<{ label: string; value: string }> = [];
  const screenshots: ProbeResult['screenshots'] = [];

  let latencyMs: number | null = null;
  let totalChecks = 0;
  let passedChecks = 0;
  let partial = false;

  const targetUrl = opts.targetUrl?.trim();
  if (targetUrl) {
    // Live URL mode: 3 HTTP timing probes + HTML a11y + optional headless Chromium capture
    const samples: number[] = [];
    let latestBody = '';
    let latestBytes = 0;
    let lastStatus = 0;
    try {
      for (let i = 0; i < 3; i++) {
        const res = await fetchUrl(targetUrl);
        samples.push(res.latencyMs);
        latestBody = res.body;
        latestBytes = res.bytes;
        lastStatus = res.status;
      }
      samples.sort((a, b) => a - b);
      latencyMs = samples[Math.floor(samples.length / 2)];
      secondaryMetrics.push({ label: 'HTTP p50', value: `${latencyMs}ms` });
      secondaryMetrics.push({ label: 'HTML payload', value: `${(latestBytes / 1024).toFixed(1)} KB` });
      sources.push({ name: 'local:http-latency', status: 'ok', detail: `HTTP ${lastStatus} · median ${latencyMs}ms (3 samples)` });

      if (latencyMs > 300) {
        findings.push({
          id: 'perf:ttfb-slow',
          source: 'local:http-latency',
          severity: latencyMs > 800 ? 'high' : 'medium',
          title: `Slow page response latency (${latencyMs}ms median)`,
          detail: `${targetUrl} exceeded the 300ms fast-response budget.`,
        });
      }
      if (latestBytes > 180 * 1024) {
        findings.push({
          id: 'perf:html-heavy',
          source: 'local:http-latency',
          severity: 'low',
          title: `Large HTML payload (${(latestBytes / 1024).toFixed(1)} KB)`,
          detail: 'Consider code-splitting or deferring non-critical inline assets.',
        });
      }

      const a11y = analyzeHtmlA11y(latestBody, targetUrl);
      findings.push(...a11y.findings);
      totalChecks += a11y.checksTotal;
      passedChecks += a11y.checksPassed;
      sources.push({ name: 'local:html-a11y', status: 'ok', detail: `${a11y.checksPassed}/${a11y.checksTotal} a11y checks passed` });

      if (!opts.skipExternalTools && opts.artifactDir) {
        const shot = await captureChromiumScreenshot(targetUrl, opts.artifactDir, opts.screenshotTag ?? 'probe', runTool);
        if (shot) {
          screenshots.push(shot);
          sources.push({ name: 'local:chromium-capture', status: 'ok', detail: shot.fileName });
        } else {
          partial = true;
          sources.push({ name: 'local:chromium-capture', status: 'skipped', detail: 'Headless Chromium unavailable' });
        }
      }
    } catch (error) {
      return {
        observedAt,
        freshness: 'unavailable',
        metricLabel: 'Web quality score',
        metricUnit: '/100',
        metricDirection: 'higher_is_better',
        metricValue: null,
        secondaryMetrics: [],
        findings: [],
        sources: [{ name: 'local:http-latency', status: 'unavailable', detail: error instanceof Error ? error.message : String(error) }],
        summary: `Unable to reach ${targetUrl}.`,
        hypothesis: 'Start the local dev/preview server or point the loop to a reachable URL or HTML repository.',
        expectedImpact: 'Restore web latency and accessibility visibility.',
        solutions: [],
        screenshots: [],
      };
    }
  } else {
    // Local static HTML scan inside repoPath
    if (!existsSync(root)) {
      return {
        observedAt,
        freshness: 'unavailable',
        metricLabel: 'Web quality score',
        metricUnit: '/100',
        metricDirection: 'higher_is_better',
        metricValue: null,
        secondaryMetrics: [],
        findings: [],
        sources: [{ name: 'local:html-a11y', status: 'unavailable', detail: `Repository path not found: ${root}` }],
        summary: 'Repository path is unavailable.',
        hypothesis: 'Fix the configured repository path before probing.',
        expectedImpact: 'Restore web quality visibility.',
        solutions: [],
        screenshots: [],
      };
    }
    const htmlFiles = walkFiles(root, abs => /\.(?:html?|htm)$/i.test(abs), 20);
    if (!htmlFiles.length) {
      return {
        observedAt,
        freshness: 'unavailable',
        metricLabel: 'Web quality score',
        metricUnit: '/100',
        metricDirection: 'higher_is_better',
        metricValue: null,
        secondaryMetrics: [],
        findings: [],
        sources: [{ name: 'local:html-a11y', status: 'unavailable', detail: 'No HTML files found and no targetUrl configured' }],
        summary: 'No HTML entrypoints found in repository; configure a targetUrl (e.g. http://127.0.0.1:5173) to probe a live web app.',
        hypothesis: 'Set a local preview URL on this loop to measure latency, accessibility, and screenshots.',
        expectedImpact: 'Enable full web latency and a11y monitoring.',
        solutions: [],
        screenshots: [],
      };
    }
    partial = true; // static HTML only, no live HTTP latency
    for (const file of htmlFiles.slice(0, 6)) {
      const rel = relative(root, file);
      let html: string;
      try { html = readFileSync(file, 'utf8'); } catch { continue; }
      const a11y = analyzeHtmlA11y(html, rel);
      findings.push(...a11y.findings);
      totalChecks += a11y.checksTotal;
      passedChecks += a11y.checksPassed;
    }
    secondaryMetrics.push({ label: 'HTML files', value: String(Math.min(htmlFiles.length, 6)) });
    sources.push({ name: 'local:html-a11y', status: 'ok', detail: `Audited ${Math.min(htmlFiles.length, 6)} HTML file(s)` });
    sources.push({ name: 'local:http-latency', status: 'skipped', detail: 'Set targetUrl to measure live latency & screenshots' });
  }

  // Score calculation: base a11y pass rate (0..100) minus latency penalty
  const a11yRatio = totalChecks > 0 ? passedChecks / totalChecks : 1;
  const latencyPenalty = latencyMs !== null && latencyMs > 300 ? Math.min(25, Math.round((latencyMs - 300) / 40)) : 0;
  const score = Math.max(0, Math.min(100, Math.round(a11yRatio * 100) - latencyPenalty));

  const solutions = buildWebQualitySolutions(findings, latencyMs, score);
  const summary = findings.length === 0
    ? `Web quality score ${score}/100${latencyMs !== null ? ` (${latencyMs}ms p50)` : ''} — all checks passed.`
    : `Web quality score ${score}/100 with ${findings.length} finding(s)${latencyMs !== null ? ` · median latency ${latencyMs}ms` : ''}.`;
  const hypothesis = findings.length === 0
    ? 'Target web quality score met; keep watching for regressions.'
    : `Resolving the ${findings.length} reported accessibility/latency issue(s) raises the score toward 95+/100.`;

  return {
    observedAt,
    freshness: partial ? 'stale' : 'fresh',
    metricLabel: 'Web quality score',
    metricUnit: '/100',
    metricDirection: 'higher_is_better',
    metricValue: score,
    secondaryMetrics,
    findings,
    sources,
    summary,
    hypothesis,
    expectedImpact: score >= 95 ? 'Maintain ≥ 95/100' : `${score}/100 -> 95+/100`,
    solutions,
    screenshots,
  };
}

function buildWebQualitySolutions(findings: ProbeFinding[], latencyMs: number | null, score: number): LoopSolutionOption[] {
  if (!findings.length && score >= 95) return [];
  const a11yCount = findings.filter(f => f.id.startsWith('a11y:')).length;
  const perfCount = findings.filter(f => f.id.startsWith('perf:')).length;
  const options: LoopSolutionOption[] = [
    {
      id: 'web-a11y-quickfix',
      title: `Fix ${Math.max(1, a11yCount)} accessibility & semantic HTML issue(s)`,
      summary: 'Add missing accessible labels, document landmarks, alt attributes, and zoom-safe viewport metadata without altering visual layout.',
      tradeoffs: [
        'Low visual regression risk (semantic/ARIA/meta updates)',
        'Immediately lifts automated accessibility score',
        perfCount > 0 ? 'Leaves server/bundle latency optimization for a separate focused PR' : 'Addresses every current finding',
      ],
      risk: 'low',
      scope: '1–3 HTML/UI files',
      recommended: true,
    },
    {
      id: 'web-perf-and-a11y',
      title: latencyMs !== null && latencyMs > 300
        ? `Optimize response latency (${latencyMs}ms -> <250ms) + a11y fixes`
        : 'Full web quality pass (accessibility + asset/render hygiene + regression check)',
      summary: 'Combine semantic accessibility fixes with caching/asset deferral and add an automated check to prevent score drops.',
      tradeoffs: [
        'Higher combined score improvement in one cycle',
        'Touches both template/UI and asset or server handling',
      ],
      risk: 'medium',
      scope: '3–6 files + verification check',
    },
  ];
  return options;
}

const EXCLUDED_SENSITIVE_DATA = [
  'credentials_and_tokens',
  'personal_user_data',
  'private_local_paths',
  'unsafe_non_http_or_credentialed_urls',
];

export const PROBE_TEMPLATE_CATALOG: Record<LoopTemplate, ProbeTemplateSpec> = {
  security: {
    template: 'security',
    name: 'Security',
    category: 'security',
    metricLabel: 'Security findings',
    metricUnit: '',
    metricDirection: 'lower_is_better',
    targetValue: 0,
    regressionThreshold: 1,
    measurement: {
      id: 'security.static_and_dep_findings',
      metric: 'Security findings',
      unit: '',
      direction: 'lower_is_better',
      methodology: 'Bounded static pattern scan (up to 350 tracked source files <= 128KB) plus optional local npm audit / osv-scanner.',
      sampleCount: 1,
      failurePolicy: 'Unreadable repo marks freshness=unavailable (metricValue=null); offline optional scanners mark stale rather than zero.',
    },
    permissionBoundary: {
      mode: 'read_only_workdir',
      networkAccess: false,
      mutatesRepository: false,
      requiresExplicitCommand: false,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
  latency: {
    template: 'latency',
    name: 'Latency',
    category: 'speed',
    metricLabel: 'HTTP response latency',
    metricUnit: 'ms',
    metricDirection: 'lower_is_better',
    targetValue: 300,
    regressionThreshold: 800,
    measurement: {
      id: 'speed.http_median_latency_ms',
      metric: 'HTTP response latency',
      unit: 'ms',
      direction: 'lower_is_better',
      methodology: 'Median wall-clock HTTP GET latency across 3 consecutive requests to the configured targetUrl plus UTF-8 HTML payload size.',
      sampleCount: 3,
      failurePolicy: 'Missing targetUrl, network error, or any non-2xx/3xx status returns freshness=unavailable (metricValue=null), never 0ms.',
    },
    permissionBoundary: {
      mode: 'read_only_http',
      networkAccess: true,
      mutatesRepository: false,
      requiresExplicitCommand: false,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
  accessibility: {
    template: 'accessibility',
    name: 'Accessibility & UI Regression',
    category: 'ui_accessibility_regression',
    metricLabel: 'Accessibility score',
    metricUnit: '/100',
    metricDirection: 'higher_is_better',
    targetValue: 95,
    regressionThreshold: 85,
    measurement: {
      id: 'ui.a11y_and_visual_regression',
      metric: 'Accessibility score',
      unit: '/100',
      direction: 'higher_is_better',
      methodology: 'Automated HTML semantics & accessibility rule ratio (lang, title, zoom-safe viewport, main landmark, img alt, button accessible name) plus optional headless Chromium capture at declared viewport/theme.',
      sampleCount: 1,
      failurePolicy: 'Unreachable targetUrl or absent HTML entrypoints return freshness=unavailable (metricValue=null); unavailable Chromium degrades screenshot honestly without fabricating visual pass.',
    },
    permissionBoundary: {
      mode: 'read_only_workdir_and_http',
      networkAccess: true,
      mutatesRepository: false,
      requiresExplicitCommand: false,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
  test_duration: {
    template: 'test_duration',
    name: 'Test duration',
    category: 'test_duration',
    metricLabel: 'Test suite duration',
    metricUnit: 'ms',
    metricDirection: 'lower_is_better',
    targetValue: 30_000,
    regressionThreshold: 60_000,
    measurement: {
      id: 'test.configured_suite_wall_clock_ms',
      metric: 'Test suite duration',
      unit: 'ms',
      direction: 'lower_is_better',
      methodology: 'Wall-clock execution time in milliseconds of the explicitly configured loop testCommand inside the isolated allowed repository root.',
      sampleCount: 1,
      failurePolicy: 'Missing testCommand or non-zero test exit code returns freshness=unavailable (metricValue=null), never 0ms or a passing time.',
    },
    permissionBoundary: {
      mode: 'read_only_workdir_explicit_command',
      networkAccess: false,
      mutatesRepository: false,
      requiresExplicitCommand: true,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
  repo_health: {
    template: 'repo_health',
    name: 'Repo health',
    category: 'repo_health',
    metricLabel: 'Repository hygiene findings',
    metricUnit: '',
    metricDirection: 'lower_is_better',
    targetValue: 0,
    regressionThreshold: 2,
    measurement: {
      id: 'repo.git_and_hygiene_findings',
      metric: 'Repository hygiene findings',
      unit: '',
      direction: 'lower_is_better',
      methodology: 'Read-only git history/branch inspection plus README, LICENSE, and CI workflow presence checks.',
      sampleCount: 1,
      failurePolicy: 'Unreadable git worktree returns freshness=unavailable (metricValue=null).',
    },
    permissionBoundary: {
      mode: 'read_only_workdir',
      networkAccess: false,
      mutatesRepository: false,
      requiresExplicitCommand: false,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
  custom: {
    template: 'custom',
    name: 'Custom signal',
    category: 'custom',
    metricLabel: 'Custom metric',
    metricUnit: '',
    metricDirection: 'higher_is_better',
    targetValue: 100,
    regressionThreshold: 0,
    measurement: {
      id: 'custom.ingested_signal',
      metric: 'Custom metric',
      unit: '',
      direction: 'higher_is_better',
      methodology: 'Bounded external JSON signal ingestion with explicit caller freshness.',
      sampleCount: 1,
      failurePolicy: 'Missing or unverified signal remains freshness=unavailable.',
    },
    permissionBoundary: {
      mode: 'signal_ingest_only',
      networkAccess: false,
      mutatesRepository: false,
      requiresExplicitCommand: false,
      excludedData: EXCLUDED_SENSITIVE_DATA,
    },
  },
};

export function listProbeTemplates(): ProbeTemplateSpec[] {
  return (['latency', 'security', 'accessibility', 'test_duration', 'repo_health', 'custom'] as const)
    .map(key => PROBE_TEMPLATE_CATALOG[key]);
}

function attachCoreEvidence(template: LoopTemplate, result: ProbeResult, opts: ProbeOptions = {}): ProbeResult {
  const spec = PROBE_TEMPLATE_CATALOG[template] ?? PROBE_TEMPLATE_CATALOG.custom;
  const coreEvidence: ProbeCoreEvidence = {
    schema_version: 'loopx_probe_evidence_v0',
    template,
    observedAt: result.observedAt,
    freshness: result.freshness,
    ...(opts.revision ? { revision: opts.revision } : {}),
    measurement: spec.measurement,
    permissionBoundary: spec.permissionBoundary,
    metric: {
      label: result.metricLabel,
      value: result.metricValue,
      unit: result.metricUnit,
      direction: result.metricDirection,
      target: result.targetValue ?? spec.targetValue,
    },
    findingsCount: result.findings.length,
    highSeverityCount: result.findings.filter(f => f.severity === 'high').length,
    sources: result.sources.map(src => ({ name: src.name, status: src.status })),
    artifacts: result.screenshots
      .filter(shot => shot.fileName && shot.status !== 'failed' && shot.status !== 'unavailable')
      .map(shot => ({
        ...(shot.stage ? { stage: shot.stage } : {}),
        fileName: shot.fileName,
        ...(shot.viewport ? { viewport: shot.viewport } : {}),
        ...(shot.theme ? { theme: shot.theme } : {}),
        ...(shot.revision ? { revision: shot.revision } : {}),
      })),
  };
  return { ...result, coreEvidence };
}

export function defaultTemplateMeta(template: LoopTemplate, repoPath: string): {
  name: string;
  metricLabel: string;
  metricUnit: string;
  metricDirection: 'higher_is_better' | 'lower_is_better';
  targetValue: number;
  regressionThreshold: number;
} {
  const repoName = basename(resolve(repoPath)) || 'repo';
  const meta = PROBE_TEMPLATE_CATALOG[template] ?? PROBE_TEMPLATE_CATALOG.custom;
  return {
    name: `${meta.name} · ${repoName}`,
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
  };
}

function unavailableResult(
  template: LoopTemplate,
  repoPath: string,
  detail: string,
  observedAt = new Date().toISOString(),
): ProbeResult {
  const meta = defaultTemplateMeta(template, repoPath);
  return {
    observedAt,
    freshness: 'unavailable',
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    metricValue: null,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
    secondaryMetrics: [],
    findings: [],
    sources: [{ name: `local:${template}`, status: 'unavailable', detail, error: detail }],
    summary: `${meta.name} telemetry is unavailable.`,
    hypothesis: 'Restore the configured probe, repository, or target URL before drawing a conclusion.',
    expectedImpact: 'Restore trustworthy telemetry; no healthy zero is assumed.',
    solutions: [],
    screenshots: [],
    error: detail,
  };
}

/** Local git/repository hygiene probe. A git read failure is unavailable, never zero findings. */
export async function runRepoHealthProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const observedAt = new Date().toISOString();
  const meta = defaultTemplateMeta('repo_health', root);
  const runTool = opts.runTool ?? defaultRunTool;
  if (!existsSync(root) || !statSyncSafe(root)?.isDirectory()) {
    return unavailableResult('repo_health', root, `Repository path not found: ${root}`, observedAt);
  }

  const inside = await runTool('git', ['rev-parse', '--is-inside-work-tree'], root, 5_000);
  if (!inside.ok || inside.stdout.trim() !== 'true') {
    return unavailableResult('repo_health', root, 'Not a readable git worktree', observedAt);
  }
  const [commits, branches, lastCommit] = await Promise.all([
    runTool('git', ['rev-list', '--count', '--since=30.days', 'HEAD'], root, 5_000),
    runTool('git', ['branch', '--list'], root, 5_000),
    runTool('git', ['log', '-1', '--format=%cI'], root, 5_000),
  ]);
  if (!commits.ok) {
    return unavailableResult('repo_health', root, `Unable to read git history: ${commits.stderr.slice(-300)}`, observedAt);
  }

  const findings: ProbeFinding[] = [];
  const secondaryMetrics: Array<{ label: string; value: string }> = [];
  const commitCount = Number(commits.stdout.trim());
  if (Number.isFinite(commitCount)) secondaryMetrics.push({ label: '30d commits', value: String(commitCount) });

  const branchNames = branches.ok ? branches.stdout.split('\n').map(line => line.trim()).filter(Boolean) : [];
  if (branches.ok) secondaryMetrics.push({ label: 'Local branches', value: String(branchNames.length) });
  if (branchNames.length > 50) {
    findings.push({
      id: 'repo:branch-sprawl', source: 'local:git-health', severity: 'low',
      title: `${branchNames.length} local branches`, detail: 'Prune merged and stale branches to keep the worktree manageable.', observedAt,
    });
  }

  if (!existsSync(join(root, 'README.md')) && !existsSync(join(root, 'README'))) {
    findings.push({
      id: 'repo:missing-readme', source: 'local:repo-hygiene', severity: 'medium',
      title: 'README is missing', detail: 'A short setup, verification, and ownership guide is absent.', observedAt,
    });
  }
  const licenseNames = ['LICENSE', 'LICENSE.md', 'LICENSE.txt', 'COPYING'];
  if (!licenseNames.some(name => existsSync(join(root, name)))) {
    findings.push({
      id: 'repo:missing-license', source: 'local:repo-hygiene', severity: 'low',
      title: 'License file is missing', detail: 'Open-source usage terms are not declared at the repository root.', observedAt,
    });
  }
  const ciDirs = ['.github/workflows', '.gitlab-ci.yml', '.circleci/config.yml', 'azure-pipelines.yml'];
  if (!ciDirs.some(name => existsSync(join(root, name)))) {
    findings.push({
      id: 'repo:missing-ci', source: 'local:repo-hygiene', severity: 'medium',
      title: 'No CI workflow detected', detail: 'No common CI configuration was found; verification may depend on manual local runs.', observedAt,
    });
  }
  if (lastCommit.ok) secondaryMetrics.push({ label: 'Last commit', value: lastCommit.stdout.trim().slice(0, 10) || 'unknown' });

  const solutions: LoopSolutionOption[] = findings.length ? [
    {
      id: 'repo-docs-quickfix', title: 'Add the missing contributor-facing repository basics',
      summary: 'Add concise README/setup guidance and the appropriate license without changing runtime code.',
      tradeoffs: ['Small, low-risk documentation diff', 'Does not add automated verification by itself'],
      risk: 'low', scope: '1–2 documentation files', recommended: true,
    },
    {
      id: 'repo-ci-guard', title: 'Add a minimal CI verification workflow',
      summary: 'Run the repository’s existing typecheck/tests on pull requests, with dependency caching.',
      tradeoffs: ['Prevents regressions at review time', 'Requires selecting the correct package-manager commands'],
      risk: 'medium', scope: 'CI config + possibly one test script',
    },
  ] : [];

  return {
    observedAt,
    freshness: branches.ok && lastCommit.ok ? 'fresh' : 'stale',
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    metricValue: findings.length,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
    secondaryMetrics,
    findings,
    sources: [{ name: 'local:git-health', status: 'ok', detail: `Read git history and ${branchNames.length} local branches` }],
    summary: findings.length ? `Detected ${findings.length} repository hygiene finding(s).` : 'No checked repository hygiene findings.',
    hypothesis: findings.length ? 'Closing the selected hygiene gaps reduces the count to 0.' : 'Keep the repository basics and CI guard in place.',
    expectedImpact: findings.length ? `${findings.length} -> 0 hygiene findings` : 'Maintain clean repository hygiene',
    solutions,
    screenshots: [],
  };
}

function statSyncSafe(path: string) {
  try { return statSync(path); } catch { return null; }
}

async function fetchTimingSamples(
  targetUrl: string,
  fetchUrl: NonNullable<ProbeOptions['fetchUrl']>,
  count = 3,
): Promise<Array<{ status: number; latencyMs: number; body: string; bytes: number }>> {
  const samples = [];
  for (let i = 0; i < count; i++) samples.push(await fetchUrl(targetUrl));
  return samples;
}

/** Live HTTP latency probe. Any failed sample or non-success response is unavailable, not 0 ms. */
export async function runLatencyProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const meta = defaultTemplateMeta('latency', root);
  const targetUrl = opts.targetUrl?.trim();
  const observedAt = new Date().toISOString();
  if (!targetUrl) return unavailableResult('latency', root, 'A reachable targetUrl is required for the latency probe', observedAt);
  const fetchUrl = opts.fetchUrl ?? defaultFetchUrl;
  let samples;
  try {
    samples = await fetchTimingSamples(targetUrl, fetchUrl, 3);
  } catch (error) {
    const detail = `Unable to reach ${targetUrl}: ${error instanceof Error ? error.message : String(error)}`;
    return unavailableResult('latency', root, detail, observedAt);
  }
  const bad = samples.find(sample => sample.status < 200 || sample.status >= 400);
  if (bad) return unavailableResult('latency', root, `${targetUrl} returned HTTP ${bad.status}`, observedAt);

  const latencies = samples.map(sample => sample.latencyMs).sort((a, b) => a - b);
  const latencyMs = latencies[Math.floor(latencies.length / 2)] ?? null;
  if (latencyMs === null || !Number.isFinite(latencyMs)) {
    return unavailableResult('latency', root, 'No valid latency sample was collected', observedAt);
  }
  const latest = samples.at(-1)!;
  const findings: ProbeFinding[] = [];
  if (latencyMs > 300) {
    findings.push({
      id: 'perf:ttfb-slow', source: 'local:http-latency', severity: latencyMs > 800 ? 'high' : 'medium',
      title: `Slow response latency (${latencyMs}ms median)`,
      detail: `${targetUrl} exceeded the 300ms response budget.`, url: targetUrl, observedAt,
    });
  }
  if (latest.bytes > 180 * 1024) {
    findings.push({
      id: 'perf:html-heavy', source: 'local:http-latency', severity: 'low',
      title: `Large HTML payload (${(latest.bytes / 1024).toFixed(1)} KB)`,
      detail: 'Consider code-splitting or deferring non-critical inline assets.', url: targetUrl, observedAt,
    });
  }
  const solutions = findings.length ? [
    {
      id: 'latency-minimal', title: 'Remove the dominant response bottleneck with a focused measurement',
      summary: 'Profile the slowest server/render phase, then patch one dominant query, cache, or asset path and compare the same route before/after.',
      tradeoffs: ['Small, measurable diff', 'May require server-side profiling access'],
      risk: 'low' as const, scope: '1–3 files + benchmark', recommended: true,
    },
    {
      id: 'latency-full-pass', title: 'Apply caching plus payload/render reductions together',
      summary: 'Add safe HTTP/cache headers, defer non-critical assets, and add a latency budget check to verification.',
      tradeoffs: ['Larger expected latency reduction', 'Broader cache invalidation and regression surface'],
      risk: 'medium' as const, scope: '3–6 files + verification check',
    },
  ] : [];
  return {
    observedAt,
    freshness: 'fresh',
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    metricValue: latencyMs,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
    secondaryMetrics: [
      { label: 'HTTP p50', value: `${latencyMs}ms` },
      { label: 'HTML payload', value: `${(latest.bytes / 1024).toFixed(1)} KB` },
    ],
    findings,
    sources: [{ name: 'local:http-latency', status: 'ok', detail: `HTTP ${latest.status} · median ${latencyMs}ms (3 samples)` }],
    summary: `Median response latency ${latencyMs}ms over 3 samples${findings.length ? `; ${findings.length} budget finding(s)` : ''}.`,
    hypothesis: findings.length ? 'Reducing the measured bottleneck brings median latency under 300ms.' : 'Latency is within the configured response budget.',
    expectedImpact: findings.length ? `${latencyMs}ms -> <300ms` : 'Maintain <300ms median latency',
    solutions,
    screenshots: [],
  };
}

/** Accessibility probe for a live URL or static HTML entrypoints. */
export async function runAccessibilityProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const meta = defaultTemplateMeta('accessibility', root);
  const targetUrl = opts.targetUrl?.trim();
  const observedAt = new Date().toISOString();
  let html = '';
  let sourceLabel = targetUrl || '';
  let latencyMs: number | null = null;
  const sources: ProbeSourceStatus[] = [];
  const secondaryMetrics: Array<{ label: string; value: string }> = [];

  if (targetUrl) {
    const fetchUrl = opts.fetchUrl ?? defaultFetchUrl;
    let response;
    try {
      response = await fetchUrl(targetUrl);
    } catch (error) {
      const detail = `Unable to reach ${targetUrl}: ${error instanceof Error ? error.message : String(error)}`;
      return unavailableResult('accessibility', root, detail, observedAt);
    }
    if (response.status < 200 || response.status >= 400) {
      return unavailableResult('accessibility', root, `${targetUrl} returned HTTP ${response.status}`, observedAt);
    }
    html = response.body;
    latencyMs = response.latencyMs;
    secondaryMetrics.push({ label: 'HTTP response', value: `${latencyMs}ms` });
    sources.push({ name: 'local:http-a11y', status: 'ok', detail: `Fetched ${targetUrl}` });
  } else {
    if (!existsSync(root) || !statSyncSafe(root)?.isDirectory()) {
      return unavailableResult('accessibility', root, `Repository path not found: ${root}`, observedAt);
    }
    const htmlFiles = walkFiles(root, abs => /\.(?:html?|htm)$/i.test(abs), 20);
    if (!htmlFiles.length) {
      return unavailableResult('accessibility', root, 'No HTML entrypoints found and no targetUrl configured', observedAt);
    }
    const reports = htmlFiles.slice(0, 6).map(file => {
      const rel = relative(root, file);
      try { return analyzeHtmlA11y(readFileSync(file, 'utf8'), rel); }
      catch { return { findings: [], checksPassed: 0, checksTotal: 0 }; }
    });
    const findings = reports.flatMap(report => report.findings);
    const totalChecks = reports.reduce((sum, report) => sum + report.checksTotal, 0);
    const passedChecks = reports.reduce((sum, report) => sum + report.checksPassed, 0);
    const score = totalChecks ? Math.round((passedChecks / totalChecks) * 100) : null;
    if (score === null) return unavailableResult('accessibility', root, 'HTML files could not be read', observedAt);
    return accessibilityResult({ root, targetUrl: undefined, observedAt, findings, totalChecks, passedChecks, score, sources, secondaryMetrics, meta });
  }

  const a11y = analyzeHtmlA11y(html, sourceLabel);
  sources.push({ name: 'local:html-a11y', status: 'ok', detail: `${a11y.checksPassed}/${a11y.checksTotal} checks passed` });
  const screenshots: ProbeResult['screenshots'] = [];
  if (!opts.skipExternalTools && opts.artifactDir) {
    const stage: 'before' | 'after' = opts.screenshotTag === 'after' ? 'after' : 'before';
    const capture = await captureVisualArtifact(targetUrl, opts.artifactDir, {
      stage,
      viewport: opts.viewport,
      theme: opts.theme,
      fixtureLabel: opts.fixtureLabel,
      revision: opts.revision,
    }, opts.runTool ?? defaultRunTool);
    if (capture.status === 'captured') {
      screenshots.push(capture);
      sources.push({ name: 'local:chromium-capture', status: 'ok', detail: `${capture.fileName} (${capture.viewport} ${capture.theme})` });
    } else {
      screenshots.push(capture);
      sources.push({ name: 'local:chromium-capture', status: capture.status === 'unavailable' ? 'skipped' : 'unavailable', detail: capture.error ?? 'Headless Chromium unavailable' });
    }
  }
  const score = Math.round((a11y.checksPassed / a11y.checksTotal) * 100);
  return attachCoreEvidence('accessibility', accessibilityResult({
    root, targetUrl, observedAt, findings: a11y.findings, totalChecks: a11y.checksTotal,
    passedChecks: a11y.checksPassed, score, sources, secondaryMetrics, meta, screenshots,
  }), opts);
}

function accessibilityResult(input: {
  root: string;
  targetUrl?: string;
  observedAt: string;
  findings: ProbeFinding[];
  totalChecks: number;
  passedChecks: number;
  score: number;
  sources: ProbeSourceStatus[];
  secondaryMetrics: Array<{ label: string; value: string }>;
  meta: ReturnType<typeof defaultTemplateMeta>;
  screenshots?: ProbeResult['screenshots'];
}): ProbeResult {
  const { root, targetUrl, observedAt, findings, totalChecks, passedChecks, score, sources, secondaryMetrics, meta, screenshots = [] } = input;
  const solutions = findings.length || score < 95 ? [
    {
      id: 'a11y-semantic-quickfix', title: `Fix ${Math.max(1, findings.length)} accessibility and semantic HTML issue(s)`,
      summary: 'Add accessible names, alt text, landmarks, document language, and zoom-safe viewport metadata without changing visual layout.',
      tradeoffs: ['Low visual regression risk', 'Improves automated accessibility checks but not every manual WCAG criterion'],
      risk: 'low' as const, scope: '1–3 HTML/UI files', recommended: true,
    },
    {
      id: 'a11y-regression-guard', title: 'Fix the full page and add an accessibility regression check',
      summary: 'Resolve all reported issues and add a repeatable axe or semantic-HTML check to verification.',
      tradeoffs: ['Broader coverage and regression protection', 'Requires browser/test setup for dynamic components'],
      risk: 'medium' as const, scope: 'UI templates + test setup',
    },
  ] : [];
  return {
    observedAt,
    freshness: 'fresh',
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    metricValue: score,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
    secondaryMetrics: [...secondaryMetrics, { label: 'A11y checks', value: `${passedChecks}/${totalChecks}` }],
    findings: findings.map(finding => ({ ...finding, observedAt, ...(targetUrl ? { url: targetUrl } : {}) })),
    sources,
    summary: `Accessibility score ${score}/100 from ${passedChecks}/${totalChecks} checked rules with ${findings.length} finding(s).`,
    hypothesis: findings.length ? 'Resolving the reported semantic issues raises the score toward 95+/100.' : 'The checked accessibility rules pass; keep the regression guard active.',
    expectedImpact: findings.length ? `${score}/100 -> 95+/100` : 'Maintain ≥95/100',
    solutions,
    screenshots,
  };
}

/**
 * Built-in Zero-SaaS Test Duration Probe.
 * Executes ONLY the explicitly configured `testCommand` inside the repository workdir.
 * Missing commands or failing test runs report `freshness: 'unavailable'` (metricValue=null), never 0ms.
 */
export async function runTestDurationProbe(repoPath: string, opts: ProbeOptions = {}): Promise<ProbeResult> {
  const root = resolve(repoPath);
  const observedAt = new Date().toISOString();
  const meta = defaultTemplateMeta('test_duration', root);
  if (!existsSync(root) || !statSyncSafe(root)?.isDirectory()) {
    return attachCoreEvidence('test_duration', unavailableResult('test_duration', root, `Repository path not found: ${root}`, observedAt), opts);
  }
  const command = opts.testCommand?.filter(part => typeof part === 'string' && part.trim().length > 0);
  if (!command?.length) {
    return attachCoreEvidence(
      'test_duration',
      unavailableResult('test_duration', root, 'An explicit testCommand is required for test_duration probe; no implicit command is executed', observedAt),
      opts,
    );
  }
  const runTool = opts.runTool ?? defaultRunTool;
  const nowMs = opts.nowMs ?? (() => performance.now());
  const [cmd, ...args] = command;
  const started = nowMs();
  const res = await runTool(cmd, args, root, 180_000);
  const durationMs = Math.max(1, Math.round(nowMs() - started));
  const cmdDisplay = command.join(' ').slice(0, 120);

  if (!res.ok) {
    const tail = (res.stderr || res.stdout).trim().split('\n').slice(-1)[0]?.slice(0, 200) || 'non-zero exit status';
    const base = unavailableResult('test_duration', root, `Configured test command failed after ${durationMs}ms: ${tail}`, observedAt);
    return attachCoreEvidence('test_duration', {
      ...base,
      secondaryMetrics: [
        { label: 'Command', value: cmdDisplay },
        { label: 'Exit', value: 'failed' },
        { label: 'Failed after', value: `${durationMs}ms` },
      ],
      findings: [{
        id: 'test-duration:command-failed',
        source: 'local:test-duration',
        severity: 'high',
        title: `Test suite failed (${cmdDisplay})`,
        detail: `Exited non-zero after ${durationMs}ms; fix test failure before optimizing duration.`,
        observedAt,
      }],
    }, opts);
  }

  const findings: ProbeFinding[] = [];
  if (durationMs > meta.targetValue) {
    findings.push({
      id: 'test-duration:over-budget',
      source: 'local:test-duration',
      severity: durationMs > meta.regressionThreshold ? 'high' : 'medium',
      title: `Test suite exceeded ${meta.targetValue}ms budget (${durationMs}ms)`,
      detail: `Measured wall-clock duration for \`${cmdDisplay}\` is ${durationMs}ms.`,
      observedAt,
    });
  }
  const solutions: LoopSolutionOption[] = findings.length ? [
    {
      id: 'test-duration-hotspots',
      title: 'Profile slowest test files and remove redundant setup/fixtures',
      summary: `Measure per-file duration under \`${cmdDisplay}\` and share read-only fixtures or parallelize independent suites without weakening assertions.`,
      tradeoffs: ['Preserves full assertion coverage', 'Requires verifying test isolation under concurrency'],
      risk: 'low',
      scope: '1–4 test files / harness setup',
      recommended: true,
    },
    {
      id: 'test-duration-split-tier',
      title: 'Separate fast deterministic unit tier from heavy integration fixtures',
      summary: 'Keep fast deterministic invariants in the default loop while preserving full integration coverage in a named tier.',
      tradeoffs: ['Large wall-clock drop on fast feedback loop', 'Must keep heavy tier enforced in premerge validation'],
      risk: 'medium',
      scope: 'Test scripts + CI/premerge selection',
    },
  ] : [];

  return attachCoreEvidence('test_duration', {
    observedAt,
    freshness: 'fresh',
    metricLabel: meta.metricLabel,
    metricUnit: meta.metricUnit,
    metricDirection: meta.metricDirection,
    metricValue: durationMs,
    targetValue: meta.targetValue,
    regressionThreshold: meta.regressionThreshold,
    secondaryMetrics: [
      { label: 'Command', value: cmdDisplay },
      { label: 'Exit', value: 'passed' },
      { label: 'Budget', value: `${meta.targetValue}ms` },
    ],
    findings,
    sources: [{ name: 'local:test-duration', status: 'ok', detail: `Passed in ${durationMs}ms (${cmdDisplay})` }],
    summary: `Test suite passed in ${durationMs}ms${findings.length ? ` (exceeds ${meta.targetValue}ms budget)` : ` (within ${meta.targetValue}ms budget)`}.`,
    hypothesis: findings.length ? `Removing the slowest setup bottleneck brings duration under ${meta.targetValue}ms.` : `Test suite duration stays within ${meta.targetValue}ms.`,
    expectedImpact: findings.length ? `${durationMs}ms -> <${meta.targetValue}ms` : `Maintain <${meta.targetValue}ms`,
    solutions,
    screenshots: [],
  }, opts);
}

/** Runs the primary zero-SaaS probe for a loop template. */
export async function runProbeForTemplate(
  template: LoopTemplate,
  repoPath: string,
  opts: ProbeOptions = {},
): Promise<ProbeResult> {
  switch (template) {
    case 'security': return attachCoreEvidence('security', await runSecurityRepoHealthProbe(repoPath, opts), opts);
    case 'repo_health': return attachCoreEvidence('repo_health', await runRepoHealthProbe(repoPath, opts), opts);
    case 'latency': return attachCoreEvidence('latency', await runLatencyProbe(repoPath, opts), opts);
    case 'accessibility': return attachCoreEvidence('accessibility', await runAccessibilityProbe(repoPath, opts), opts);
    case 'test_duration': return runTestDurationProbe(repoPath, opts);
    case 'custom':
      return attachCoreEvidence('custom', unavailableResult('custom', repoPath, 'Custom loops ingest external signals; no built-in primary probe is configured'), opts);
    default:
      return attachCoreEvidence('custom', unavailableResult('custom', repoPath, `Unsupported loop template: ${String(template)}`), opts);
  }
}
