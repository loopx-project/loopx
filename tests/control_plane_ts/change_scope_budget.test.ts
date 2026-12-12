import assert from 'node:assert/strict';
import test from 'node:test';
import {assessChangeScopeBudget} from '../../loopx/control_plane/capabilities/change_scope_budget.ts';

test('known merge and review evidence raise advisory signals while unknown counts remain null', () => {
  const diff = {changed_files: 2, additions: 1200, deletions: 0};
  const partial = assessChangeScopeBudget({...diff, commit_count: 3});
  assert.equal(partial.status, 'elevated_scope');
  assert.equal(partial.merge_commit_count, null);
  assert.equal(partial.request_changes_rounds, null);
  assert.equal(partial.history_complete, false);

  const known = assessChangeScopeBudget({
    ...diff, commit_count: 7, merge_commit_count: 3, request_changes_rounds: 5,
  });
  assert.equal(known.status, 'large_scope');
  assert.deepEqual(known.triggered_signals, ['repeated_request_changes', 'repeated_merge_commits']);
  assert.equal(known.history_complete, true);
});

test('net subtraction takes precedence without making an authority or readiness decision', () => {
  const budget = assessChangeScopeBudget({
    changed_files: 80, additions: 1200, deletions: 2000, commit_count: 48,
    merge_commit_count: 8, request_changes_rounds: 9,
  });
  assert.equal(budget.status, 'net_subtraction');
  assert.deepEqual(budget.triggered_signals, []);
  assert.throws(() => assessChangeScopeBudget({changed_files: 2, additions: 0, deletions: 0, commit_count: -1}),
    /commit_count must be a non-negative integer/);
});
