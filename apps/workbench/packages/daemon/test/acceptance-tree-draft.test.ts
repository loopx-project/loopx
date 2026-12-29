import test from 'node:test';
import assert from 'node:assert/strict';
import { buildRetrievalLatencyGuardrailDraft, validateAcceptanceTreeDraft, type AcceptanceTreeDraft } from '../src/adapters/loopx/acceptance-tree-draft';
import { bootstrapAcceptanceTree } from '../../../../../loopx/control_plane/goals/acceptance_tree.ts';

const VALID_SEAL = `sha256:${'a'.repeat(64)}`;

test('buildRetrievalLatencyGuardrailDraft emits a valid M1-bound Core bootstrap-tree document', () => {
  const validated = validateAcceptanceTreeDraft(buildRetrievalLatencyGuardrailDraft({
    targetP95Ms: 150, recallCheckArgv: ['python3', 'scripts/check_recall.py'], p95MeasureArgv: ['python3', 'scripts/measure_p95.py'],
    timeoutSeconds: 45, sealedHoldoutRef: VALID_SEAL,
  }));
  assert.equal(validated.ok, true);
  if (!validated.ok) return;
  assert.equal(validated.document.workspace_provider, 'local_git_worktree');
  assert.equal(validated.document.sealed_holdout_ref, VALID_SEAL);
  assert.deepEqual(validated.document.gates.map(g => g.id), ['gate.recall_zero_loss', 'gate.p95_target']);
  assert.deepEqual(validated.document.gates[1]?.threshold, { operator: '<=', value: 150, unit: 'ms' });
  assert.deepEqual(validated.document.metrics[0], {
    id: 'metric.retrieval_p95', title: 'Retrieval P95 latency', metric: 'retrieval_p95_ms', unit: 'ms', higher_is_better: false,
    primary: true, theoretical_bound: 0, prerequisite_gate_ids: ['gate.recall_zero_loss'], measure_argv: ['python3', 'scripts/measure_p95.py'],
    timeout_seconds: 45, runner_strategy: 'single_shot', sealed_holdout_ref: VALID_SEAL,
  });
});

test('accepts higher_is_better throughput drafts with explicit direction and unit', () => {
  const draft: AcceptanceTreeDraft = {
    gates: [
      { id: 'gate.unit_tests', title: 'Unit invariants pass', check_argv: ['pytest', '-q', 'tests/unit'] },
      { id: 'gate.qps_floor', title: 'Throughput >= 500 qps', check_argv: ['python3', 'bench/measure_qps.py'], threshold: { operator: '>=', value: 500, unit: 'qps' } },
    ],
    metrics: [{ id: 'metric.throughput', title: 'Query throughput', metric: 'throughput_qps', unit: 'qps', higher_is_better: true, prerequisite_gate_ids: ['gate.unit_tests'], measure_argv: ['python3', 'bench/measure_qps.py'] }],
  };
  const validated = validateAcceptanceTreeDraft(draft);
  assert.equal(validated.ok, true);
  if (!validated.ok) return;
  assert.equal(validated.document.metrics[0]?.higher_is_better, true);
  assert.equal(validated.document.metrics[0]?.unit, 'qps');
});

test('rejects threshold-only trees without a correctness/invariant gate', () => {
  const validated = validateAcceptanceTreeDraft({
    gates: [{ id: 'gate.p95_target', title: 'P95 <= 150ms', check_argv: ['python3', 'measure_p95.py'], threshold: { operator: '<=', value: 150, unit: 'ms' } }],
    metrics: [{ id: 'metric.p95', title: 'P95', metric: 'p95_ms', unit: 'ms', higher_is_better: false, prerequisite_gate_ids: ['gate.p95_target'], measure_argv: ['python3', 'measure_p95.py'] }],
  });
  assert.equal(validated.ok, false);
  if (validated.ok) return;
  const codes = new Set(validated.issues.map(i => i.code));
  assert.ok(codes.has('missing_correctness_gate') && codes.has('threshold_gate_as_prerequisite'));
});

test('rejects missing M1 prerequisites, unit/direction errors, shell wrappers, and local paths', () => {
  const validated = validateAcceptanceTreeDraft({
    gates: [
      { id: 'gate.recall', title: 'Recall check', check_argv: ['bash', '-c', 'python3 check_recall.py'] },
      { id: 'gate.p95', title: 'P95 target', check_argv: ['python3', '/Users/alice/bench/measure.py'], threshold: { operator: '<=', value: 150, unit: 's' } },
    ],
    metrics: [{ id: 'metric.p95', title: 'P95 latency', metric: 'p95_ms', unit: '  ', higher_is_better: 'lower', prerequisite_gate_ids: [], measure_argv: ['python3', '/tmp/measure_p95.py'], timeout_seconds: 999 }],
  });
  assert.equal(validated.ok, false);
  if (validated.ok) return;
  const codes = new Set(validated.issues.map(i => i.code));
  for (const expected of ['shell_wrapper_disallowed', 'local_path_disallowed', 'invalid_unit', 'invalid_direction', 'missing_prerequisite_gate', 'invalid_timeout'] as const) {
    assert.ok(codes.has(expected), expected);
  }
});

test('rejects threshold unit mismatch and unknown prerequisite gates', () => {
  const validated = validateAcceptanceTreeDraft({
    gates: [
      { id: 'gate.correctness', title: 'Correctness', check_argv: ['python3', 'check.py'] },
      { id: 'gate.target', title: 'Target latency', check_argv: ['python3', 'measure.py'], threshold: { operator: '<=', value: 0.15, unit: 's' } },
    ],
    metrics: [{ id: 'metric.latency', title: 'Latency', metric: 'p95_ms', unit: 'ms', higher_is_better: false, prerequisite_gate_ids: ['gate.correctness', 'gate.missing'], measure_argv: ['python3', 'measure.py'] }],
  });
  assert.equal(validated.ok, false);
  if (validated.ok) return;
  const codes = new Set(validated.issues.map(i => i.code));
  assert.ok(codes.has('unknown_prerequisite_gate') && codes.has('threshold_unit_mismatch'));
});

test('omitted policy stays absent so Core can apply pack, seal and command defaults', () => {
  for (const source of [
    { external_pack_id: 'example' },
    { sealed_holdout_ref: VALID_SEAL },
    { check_argv: ['node', 'verify.mjs'] },
    { external_pack_id: 'example', timeout_seconds: 44 },
    { check_argv: ['node', 'verify.mjs'], tier: 'auto_escalated', timeout_seconds: 22 },
  ]) {
    const gate = { id: 'gate.export', title: 'Check export', ...source };
    const result = validateAcceptanceTreeDraft({ gates: [gate] });
    assert.equal(result.ok, true);
    if (!result.ok) continue;
    assert.deepEqual(result.document.gates, [gate]);
    const goal = { goal_id: 'exports', objective: 'Verify export behavior' };
    assert.deepEqual(
      bootstrapAcceptanceTree({ ...goal, ...result.document }),
      bootstrapAcceptanceTree({ ...goal, gates: [gate] }),
    );
  }
});

test('a draft rejects invalid explicit gate policy before dispatch', () => {
  const checked = validateAcceptanceTreeDraft({ gates: [{
    id: 'gate.check', title: 'Check export', external_pack_id: 'example',
    tier: 'unsupported', timeout_seconds: 0,
  }] });
  assert.equal(checked.ok, false);
  if (!checked.ok) {
    assert.deepEqual(checked.issues.map(issue => issue.path).sort(), ['gates[0].tier', 'gates[0].timeout_seconds']);
  }
});
