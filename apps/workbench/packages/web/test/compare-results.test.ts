import test from 'node:test';
import assert from 'node:assert/strict';
import { compareResults, displayValue, integerDelta } from '../src/loopx/compare-results.js';

test('aligns independent observations by unique typed IDs without using order or interpreting amounts', () => {
  const left = {items: [{id: 'a', value: 10}, {id: 'b', value: 20}]};
  const right = {items: [{value: 21, id: 'b'}, {id: 'a', value: 10}]};
  assert.deepEqual(compareResults(JSON.stringify(left, null, 2), JSON.stringify(right)), {
    structured: true, rows: [{field: 'items[id="b"].value', left: '20', right: '21'}],
  });
  assert.equal(compareResults('[{"id":1}]', '[{"id":"1"}]').rows.length, 2);
  assert.equal(compareResults('[{"id":1},{"id":1}]','[{"id":1},{"id":2}]').rows[0]?.field, '[1].id');
});

test('missing values, dotted keys and null remain distinguishable', () => {
  const {rows} = compareResults('{"a.b":null,"a":{"b":false}}','{"a":{"b":"false"},"constructor":1}');
  assert.deepEqual(rows, [
    {field: '["a.b"]', left: 'null', right: undefined},
    {field: 'a.b', left: 'false', right: '"false"'},
    {field: 'constructor', left: undefined, right: '1'},
  ]);
});

test('text comparisons preserve source lines, final newline and unsafe JSON number precision', () => {
  assert.deepEqual(compareResults('A\nB','A\nC').rows, [{field:'A · L2', left:'B'}, {field:'B · L2', right:'C'}]);
  assert.equal(compareResults('a\n','a').rows.length, 1);
  for (const text of ['{"a":1,"a":2}', '{"a":9007199254740993}', 'not JSON']) {
    assert.equal(compareResults(text, '{}').structured, false);
  }
  assert.equal(compareResults('a','a').rows.length, 0);
  assert.doesNotMatch(displayValue('/workspaces/example/tasks/tmp/result.txt\n@other'), /example|@|\n/);
});

test('reports exact signed deltas only for safe integer JSON fields', () => {
  const change = (left: string, right: string) => integerDelta({field: 'total', left, right});
  assert.equal(change('13190', '14490'), '+1300');
  assert.equal(change('14490', '13190'), '−1300');
  assert.equal(change('"123"', '456'), null);
  assert.equal(change('null', '3'), null);
  assert.equal(change('0.1', '0.2'), null);
  assert.equal(change('-9007199254740991', '9007199254740991'), null);
});
