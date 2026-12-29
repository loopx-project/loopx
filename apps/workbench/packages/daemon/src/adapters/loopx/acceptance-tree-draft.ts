/**
 * Typed, zero-regex cold-start AcceptanceTree draft validator and builder.
 *
 * Keeps Core `AcceptanceTree` as the single acceptance authority: validates structured
 * correctness/threshold gates and executable quantitative metrics (unit, direction,
 * direct argv, M1 prerequisite binding, optional holdout seal) and emits a Core
 * `bootstrap-tree` document without prose regex guessing.
 */

export type AcceptanceThresholdOperator = '<' | '<=' | '>' | '>=' | '==';
export type AcceptanceGateTier = 'default_on' | 'auto_escalated' | 'owner_gated';
export type AcceptanceRunnerStrategy = 'single_shot' | 'paired_abba';
export type AcceptanceWorkspaceProvider = 'local_git_worktree' | 'explicit_opt_in_sandbox';

export interface AcceptanceGateThresholdDraft { readonly operator: AcceptanceThresholdOperator; readonly value: number; readonly unit: string; }
export interface AcceptanceGateNodeDraft {
  readonly id: string; readonly title: string; readonly check_argv?: readonly string[];
  readonly timeout_seconds?: number; readonly threshold?: AcceptanceGateThresholdDraft | null;
  readonly sealed_holdout_ref?: string | null; readonly external_pack_id?: string | null; readonly tier?: AcceptanceGateTier;
}
export interface AcceptanceMetricNodeDraft {
  readonly id: string; readonly title: string; readonly metric: string; readonly unit: string;
  readonly higher_is_better: boolean; readonly primary?: boolean; readonly theoretical_bound?: number | null;
  readonly prerequisite_gate_ids: readonly string[]; readonly measure_argv: readonly string[];
  readonly timeout_seconds?: number; readonly runner_strategy?: AcceptanceRunnerStrategy; readonly sealed_holdout_ref?: string | null;
}
export interface AcceptanceTreeDraft {
  readonly gates: readonly AcceptanceGateNodeDraft[]; readonly metrics: readonly AcceptanceMetricNodeDraft[];
  readonly sealed_holdout_ref?: string | null; readonly workspace_provider?: AcceptanceWorkspaceProvider;
}
export type AcceptanceTreeDraftIssueCode =
  | 'invalid_draft' | 'invalid_id' | 'duplicate_id' | 'invalid_title' | 'invalid_argv'
  | 'shell_wrapper_disallowed' | 'local_path_disallowed' | 'invalid_timeout' | 'invalid_threshold'
  | 'invalid_unit' | 'invalid_direction' | 'invalid_theoretical_bound' | 'missing_correctness_gate'
  | 'missing_prerequisite_gate' | 'unknown_prerequisite_gate' | 'threshold_gate_as_prerequisite'
  | 'invalid_seal_ref' | 'invalid_runner_strategy' | 'invalid_workspace_provider'
  | 'multiple_primary_metrics' | 'threshold_unit_mismatch';
export interface AcceptanceTreeDraftIssue { readonly code: AcceptanceTreeDraftIssueCode; readonly path: string; readonly message: string; }
export interface CoreBootstrapTreeDocument {
  readonly gates: Array<Record<string, unknown>>; readonly metrics: Array<Record<string, unknown>>;
  readonly sealed_holdout_ref?: string; readonly workspace_provider: AcceptanceWorkspaceProvider;
}
export type AcceptanceTreeDraftValidationResult =
  | { readonly ok: true; readonly document: CoreBootstrapTreeDocument }
  | { readonly ok: false; readonly issues: readonly AcceptanceTreeDraftIssue[] };

const NODE_ID_RE = /^[a-z0-9][a-z0-9._-]{0,127}$/;
const SHA256_REF_RE = /^sha256:[a-f0-9]{64}$/;
const OPERATORS = new Set<string>(['<', '<=', '>', '>=', '==']);
const GATE_TIERS = new Set<string>(['default_on', 'auto_escalated', 'owner_gated']);
const STRATEGIES = new Set<string>(['single_shot', 'paired_abba']);
const PROVIDERS = new Set<string>(['local_git_worktree', 'explicit_opt_in_sandbox']);
const SHELL_BINS = new Set(['sh', 'bash', 'zsh', 'dash', 'cmd', 'cmd.exe', 'powershell', 'pwsh']);
const SHELL_FLAGS = new Set(['-c', '-lc', '/c', '-command']);
const LOCAL_PREFIXES = ['/Users/', '/home/', '/tmp/', '/private/', 'file://'];

const asObj = (v: unknown): Record<string, unknown> | null => (typeof v === 'object' && v !== null && !Array.isArray(v) ? (v as Record<string, unknown>) : null);
const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null);
const hasLocalPath = (tok: string): boolean => LOCAL_PREFIXES.some(p => tok.includes(p)) || /(?:^|[\s"'=])[A-Za-z]:\\/.test(tok);

function checkArgv(raw: unknown, path: string, required: boolean, issues: AcceptanceTreeDraftIssue[]): string[] | null {
  if (raw == null) { if (required) issues.push({ code: 'invalid_argv', path, message: 'Executable argv array is required.' }); return null; }
  if (!Array.isArray(raw) || raw.length === 0) { issues.push({ code: 'invalid_argv', path, message: 'Executable command must be a non-empty argv array.' }); return null; }
  const argv: string[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const tok = raw[i];
    if (typeof tok !== 'string' || !tok.trim()) { issues.push({ code: 'invalid_argv', path: `${path}[${i}]`, message: 'Argv tokens must be non-empty strings.' }); return null; }
    if (hasLocalPath(tok)) { issues.push({ code: 'local_path_disallowed', path: `${path}[${i}]`, message: 'Use workspace-relative paths in argv.' }); return null; }
    argv.push(tok);
  }
  const bin = argv[0]!.split('/').pop()?.toLowerCase() ?? '';
  if (SHELL_BINS.has(bin) && argv.slice(1).some(a => SHELL_FLAGS.has(a.toLowerCase()))) {
    issues.push({ code: 'shell_wrapper_disallowed', path, message: 'Use direct argv arrays instead of shell wrappers.' });
    return null;
  }
  return argv;
}

const checkTimeout = (raw: unknown, path: string, issues: AcceptanceTreeDraftIssue[]): number | undefined => {
  if (raw == null) return undefined;
  if (typeof raw === 'number' && Number.isInteger(raw) && raw >= 1 && raw <= 300) return raw;
  issues.push({ code: 'invalid_timeout', path, message: 'timeout_seconds must be an integer in 1..300.' });
  return undefined;
};

const checkSeal = (raw: unknown, path: string, issues: AcceptanceTreeDraftIssue[]): string | null =>
  raw == null ? null : (typeof raw === 'string' && SHA256_REF_RE.test(raw.trim()) ? raw.trim() : (issues.push({ code: 'invalid_seal_ref', path, message: 'sealed_holdout_ref must be sha256:<64 hex>.' }), null));

/** Deterministically validates a structured cold-start AcceptanceTree draft for Core `bootstrap-tree`. */
export function validateAcceptanceTreeDraft(rawDraft: unknown): AcceptanceTreeDraftValidationResult {
  const issues: AcceptanceTreeDraftIssue[] = [];
  const draft = asObj(rawDraft);
  if (!draft) return { ok: false, issues: [{ code: 'invalid_draft', path: '$', message: 'Draft must be an object.' }] };

  const provRaw = draft.workspace_provider ?? 'local_git_worktree';
  const workspaceProvider: AcceptanceWorkspaceProvider = typeof provRaw === 'string' && PROVIDERS.has(provRaw)
    ? (provRaw as AcceptanceWorkspaceProvider)
    : (issues.push({ code: 'invalid_workspace_provider', path: 'workspace_provider', message: 'Invalid workspace_provider.' }), 'local_git_worktree');
  const topSeal = checkSeal(draft.sealed_holdout_ref, 'sealed_holdout_ref', issues);

  const rawGates = Array.isArray(draft.gates) ? draft.gates : [];
  if (rawGates.length === 0 || rawGates.length > 64) issues.push({ code: 'missing_correctness_gate', path: 'gates', message: 'Declare 1..64 GateNodes including >=1 correctness gate.' });
  const rawMetrics = draft.metrics === undefined ? [] : draft.metrics;
  if (!Array.isArray(rawMetrics) || rawMetrics.length > 16) issues.push({ code: 'invalid_draft', path: 'metrics', message: 'metrics must be an array of at most 16 MetricNodes.' });

  const gateIds = new Set<string>();
  const correctnessGateIds = new Set<string>();
  const thresholdUnits = new Map<string, string>();
  const gates: Array<Record<string, unknown>> = [];

  for (let i = 0; i < rawGates.length; i += 1) {
    const p = `gates[${i}]`, g = asObj(rawGates[i]);
    if (!g) { issues.push({ code: 'invalid_draft', path: p, message: 'GateNode must be an object.' }); continue; }
    const id = text(g.id), title = text(g.title);
    if (!id || !NODE_ID_RE.test(id)) issues.push({ code: 'invalid_id', path: `${p}.id`, message: 'Invalid GateNode id.' });
    else if (gateIds.has(id)) issues.push({ code: 'duplicate_id', path: `${p}.id`, message: `Duplicate GateNode id '${id}'.` });
    else gateIds.add(id);
    if (!title || title.length > 240) issues.push({ code: 'invalid_title', path: `${p}.title`, message: 'GateNode title must be 1..240 chars.' });

    const argv = checkArgv(g.check_argv, `${p}.check_argv`, false, issues);
    const timeout = checkTimeout(g.timeout_seconds, `${p}.timeout_seconds`, issues);
    const seal = checkSeal(g.sealed_holdout_ref, `${p}.sealed_holdout_ref`, issues);
    const extPack = text(g.external_pack_id);
    if (!argv && !seal && !extPack) issues.push({ code: 'invalid_argv', path: `${p}.check_argv`, message: 'GateNode needs check_argv, sealed_holdout_ref, or external_pack_id.' });

    let threshold: AcceptanceGateThresholdDraft | null = null;
    if (g.threshold !== undefined && g.threshold !== null) {
      const th = asObj(g.threshold), op = th?.operator, val = th?.value, unit = text(th?.unit);
      if (!th || typeof op !== 'string' || !OPERATORS.has(op) || typeof val !== 'number' || !Number.isFinite(val) || !unit || unit.length > 32) {
        issues.push({ code: 'invalid_threshold', path: `${p}.threshold`, message: 'Threshold needs operator, finite value, and unit.' });
      } else {
        threshold = { operator: op as AcceptanceThresholdOperator, value: val, unit };
        if (id) thresholdUnits.set(id, unit);
      }
    } else if (id) correctnessGateIds.add(id);

    // Core derives policy from the gate source. Preserve omitted fields through validation.
    if (g.tier != null && (typeof g.tier !== 'string' || !GATE_TIERS.has(g.tier))) {
      issues.push({ code: 'invalid_draft', path: `${p}.tier`, message: 'Invalid GateNode tier.' });
    }
    if (id && title) {
      gates.push({
        id, title,
        ...(g.tier != null ? { tier: g.tier } : {}),
        ...(argv ? { check_argv: argv } : {}),
        ...(timeout !== undefined ? { timeout_seconds: timeout } : {}),
        ...(threshold ? { threshold } : {}),
        ...(seal ? { sealed_holdout_ref: seal } : {}),
        ...(extPack ? { external_pack_id: extPack } : {}),
      });
    }
  }
  if (rawGates.length > 0 && correctnessGateIds.size === 0) issues.push({ code: 'missing_correctness_gate', path: 'gates', message: 'At least one non-threshold correctness GateNode is required.' });

  const metricIds = new Set<string>();
  const metrics: Array<Record<string, unknown>> = [];
  let primaryCount = 0;
  let primaryUnit: string | null = null;
  const metricList = Array.isArray(rawMetrics) ? rawMetrics : [];

  for (let i = 0; i < metricList.length; i += 1) {
    const p = `metrics[${i}]`, m = asObj(metricList[i]);
    if (!m) { issues.push({ code: 'invalid_draft', path: p, message: 'MetricNode must be an object.' }); continue; }
    const id = text(m.id), title = text(m.title), metricName = text(m.metric), unit = text(m.unit);
    if (!id || !NODE_ID_RE.test(id)) issues.push({ code: 'invalid_id', path: `${p}.id`, message: 'Invalid MetricNode id.' });
    else if (metricIds.has(id)) issues.push({ code: 'duplicate_id', path: `${p}.id`, message: `Duplicate MetricNode id '${id}'.` });
    else metricIds.add(id);
    if (!title || title.length > 240) issues.push({ code: 'invalid_title', path: `${p}.title`, message: 'MetricNode title must be 1..240 chars.' });
    if (!metricName || metricName.length > 128) issues.push({ code: 'invalid_id', path: `${p}.metric`, message: 'Metric key must be 1..128 chars.' });
    if (!unit || unit.length > 32) issues.push({ code: 'invalid_unit', path: `${p}.unit`, message: 'Explicit non-empty unit is required.' });
    if (typeof m.higher_is_better !== 'boolean') issues.push({ code: 'invalid_direction', path: `${p}.higher_is_better`, message: 'Explicit boolean higher_is_better is required.' });

    const bound = m.theoretical_bound === undefined || m.theoretical_bound === null ? null : m.theoretical_bound;
    if (bound !== null && (typeof bound !== 'number' || !Number.isFinite(bound))) issues.push({ code: 'invalid_theoretical_bound', path: `${p}.theoretical_bound`, message: 'theoretical_bound must be finite or null.' });
    const measureArgv = checkArgv(m.measure_argv, `${p}.measure_argv`, true, issues);
    const timeout = checkTimeout(m.timeout_seconds, `${p}.timeout_seconds`, issues);
    const seal = checkSeal(m.sealed_holdout_ref, `${p}.sealed_holdout_ref`, issues);
    const stratRaw = m.runner_strategy ?? 'single_shot';
    const strategy: AcceptanceRunnerStrategy = typeof stratRaw === 'string' && STRATEGIES.has(stratRaw)
      ? (stratRaw as AcceptanceRunnerStrategy)
      : (issues.push({ code: 'invalid_runner_strategy', path: `${p}.runner_strategy`, message: 'Invalid runner_strategy.' }), 'single_shot');

    const prereqIds: string[] = [];
    if (!Array.isArray(m.prerequisite_gate_ids) || m.prerequisite_gate_ids.length === 0) {
      issues.push({ code: 'missing_prerequisite_gate', path: `${p}.prerequisite_gate_ids`, message: 'Bind >=1 correctness prerequisite GateNode (M1).' });
    } else {
      const seen = new Set<string>();
      for (let j = 0; j < m.prerequisite_gate_ids.length; j += 1) {
        const gid = text(m.prerequisite_gate_ids[j]);
        if (!gid || !gateIds.has(gid)) issues.push({ code: 'unknown_prerequisite_gate', path: `${p}.prerequisite_gate_ids[${j}]`, message: `Unknown gate '${String(m.prerequisite_gate_ids[j])}'.` });
        else if (thresholdUnits.has(gid)) issues.push({ code: 'threshold_gate_as_prerequisite', path: `${p}.prerequisite_gate_ids[${j}]`, message: `Threshold gate '${gid}' cannot be a metric prerequisite.` });
        else if (!seen.has(gid)) { seen.add(gid); prereqIds.push(gid); }
      }
    }

    const primary = m.primary === undefined ? i === 0 : m.primary === true;
    if (primary) {
      primaryCount += 1;
      if (primaryCount > 1) issues.push({ code: 'multiple_primary_metrics', path: `${p}.primary`, message: 'At most one primary MetricNode.' });
      if (unit) primaryUnit = unit;
    }
    if (id && title && metricName && unit && typeof m.higher_is_better === 'boolean' && measureArgv) {
      metrics.push({ id, title, metric: metricName, unit, higher_is_better: m.higher_is_better, primary, ...(typeof bound === 'number' ? { theoretical_bound: bound } : {}), prerequisite_gate_ids: prereqIds, measure_argv: measureArgv, ...(timeout !== undefined ? { timeout_seconds: timeout } : {}), runner_strategy: strategy, ...(seal ? { sealed_holdout_ref: seal } : {}) });
    }
  }

  if (primaryUnit && metrics.length === 1 && thresholdUnits.size === 1) {
    const [[gateId, gateUnit]] = [...thresholdUnits.entries()];
    if (gateUnit !== primaryUnit) issues.push({ code: 'threshold_unit_mismatch', path: `gates[${gateId}].threshold.unit`, message: `Threshold unit '${gateUnit}' != primary metric unit '${primaryUnit}'.` });
  }
  if (issues.length > 0) return { ok: false, issues };
  return { ok: true, document: { gates, metrics, ...(topSeal ? { sealed_holdout_ref: topSeal } : {}), workspace_provider: workspaceProvider } };
}

export interface RetrievalLatencyDraftOptions {
  readonly targetP95Ms?: number; readonly recallCheckArgv: readonly string[]; readonly p95MeasureArgv: readonly string[];
  readonly timeoutSeconds?: number; readonly sealedHoldoutRef?: string | null;
}

/** Structured latency template with zero-recall-loss correctness gate and M1 binding. */
export function buildRetrievalLatencyGuardrailDraft(options: RetrievalLatencyDraftOptions): AcceptanceTreeDraft {
  const targetP95Ms = options.targetP95Ms ?? 150, timeoutSeconds = options.timeoutSeconds ?? 30;
  return {
    gates: [
      { id: 'gate.recall_zero_loss', title: 'Zero missed retrieval results (100% golden recall)', check_argv: [...options.recallCheckArgv], timeout_seconds: timeoutSeconds, tier: 'default_on', ...(options.sealedHoldoutRef ? { sealed_holdout_ref: options.sealedHoldoutRef } : {}) },
      { id: 'gate.p95_target', title: `Retrieval P95 latency <= ${targetP95Ms} ms`, check_argv: [...options.p95MeasureArgv], timeout_seconds: timeoutSeconds, threshold: { operator: '<=', value: targetP95Ms, unit: 'ms' }, tier: 'owner_gated' },
    ],
    metrics: [
      { id: 'metric.retrieval_p95', title: 'Retrieval P95 latency', metric: 'retrieval_p95_ms', unit: 'ms', higher_is_better: false, primary: true, theoretical_bound: 0, prerequisite_gate_ids: ['gate.recall_zero_loss'], measure_argv: [...options.p95MeasureArgv], timeout_seconds: timeoutSeconds, runner_strategy: 'single_shot', ...(options.sealedHoldoutRef ? { sealed_holdout_ref: options.sealedHoldoutRef } : {}) },
    ],
    ...(options.sealedHoldoutRef ? { sealed_holdout_ref: options.sealedHoldoutRef } : {}),
    workspace_provider: 'local_git_worktree',
  };
}
