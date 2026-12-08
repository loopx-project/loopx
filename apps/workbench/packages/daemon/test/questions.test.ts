import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formQuestions, mergeQuestionCompanions, questionAnswerValues } from '../src/adapters/questions.js';
import type { UserQuestion } from '../src/adapters/types.js';
import { askUserQuestionsToCreateRequest } from '@agentclientprotocol/claude-agent-acp/dist/elicitation.js';

test('installed Claude ACP producer emits four fields that render as exactly two questions', () => {
  const request = askUserQuestionsToCreateRequest([
    { question: 'Choose a format', header: 'Format', options: [{ label: 'CSV', description: 'Text table' }, { label: 'JSON', description: 'Structured data' }], multiSelect: false },
    { question: 'Choose checks', header: 'Checks', options: [{ label: 'Unit', description: 'Fast tests' }, { label: 'Build', description: 'Production output' }], multiSelect: true },
  ], 'session', 'ask');
  assert.deepEqual(Object.keys(request.requestedSchema.properties), ['question_0', 'question_0_custom', 'question_1', 'question_1_custom']);
  const questions = formQuestions(request.requestedSchema, request.message)!;
  assert.equal(questions.length, 2);
  assert.deepEqual(questions.map(q => q.customFieldId), ['question_0_custom', 'question_1_custom']);
  assert.deepEqual(questions.map(q => q.question), ['Choose a format', 'Choose checks']);
  assert.ok(questions.every(q => q.freeText && !q.required));
});

for (const vocabulary of ['enum', 'oneOf', 'anyOf']) {
  for (const multiple of [false, true]) {
    test(`form questions merge optional plain companions for ${vocabulary}, multiple=${multiple}`, () => {
      const choices = vocabulary === 'enum' ? { enum: ['a', 'b'] }
        : { [vocabulary]: [{ const: 'a', title: 'Alpha' }, { const: 'b', title: 'Beta' }] };
      const questions = formQuestions({ type: 'object', required: ['pick'], properties: {
        pick_custom: { type: 'string', title: '自定义回答', description: '自由填写' },
        pick: multiple ? { type: 'array', items: { type: 'string', ...choices } } : { type: 'string', ...choices },
        notes: { type: 'string', title: 'Other notes' },
      } }, 'Choose')!;
      assert.deepEqual(questions.map(q => q.id), ['pick', 'notes']);
      assert.equal(questions[0].customFieldId, 'pick_custom');
      assert.equal(questions[0].freeText, true);
      assert.equal(questions[0].multiple, multiple);
      assert.equal(questions[0].required, true);
      assert.deepEqual(questions[0].options.map(o => o.value), ['a', 'b']);
      assert.equal(questions[1].customFieldId, undefined);
    });
  }
}

test('form questions keep required, constrained and unrelated custom fields independent', () => {
  for (const companion of [
    { type: 'string', enum: ['x'] },
    { type: 'string', oneOf: [{ const: 'x' }] },
    { type: 'string', anyOf: [{ const: 'x' }] },
    { type: 'array', items: { type: 'string' } },
    { type: 'boolean' },
  ]) {
    const questions = formQuestions({ type: 'object', properties: {
      pick: { type: 'string', enum: ['a'] }, pick_custom: companion,
    } }, 'Choose')!;
    assert.deepEqual(questions.map(q => q.id), ['pick', 'pick_custom']);
    assert.equal(questions[0].customFieldId, undefined);
    assert.equal(questions[0].freeText, false);
  }
  const questions = formQuestions({ type: 'object', required: ['pick_custom'], properties: {
    pick: { type: 'string', enum: ['a'] }, pick_custom: { type: 'string', title: 'Other' },
    notes: { type: 'string' }, notes_custom: { type: 'string' },
    flag: { type: 'boolean' }, flag_custom: { type: 'string' },
    orphan_custom: { type: 'string' },
  } }, 'Choose')!;
  assert.equal(questions.length, 7);
  assert.ok(questions.every(q => q.customFieldId === undefined));
});

test('legacy companion projection matches adjacent typed structure even for true/false string choices', () => {
  const legacy = [
    { id: 'pick', question: 'Pick', required: true, freeText: false,
      options: [{ value: 'true', label: 'True' }, { value: 'false', label: 'False' }] },
    { id: 'pick_custom', question: '补充', required: false, freeText: true, options: [] },
  ];
  const projected = mergeQuestionCompanions(legacy);
  assert.equal(projected.length, 1);
  assert.equal(projected[0].customFieldId, 'pick_custom');
  assert.equal(projected[0].freeText, true);
  assert.equal(legacy.length, 2);
  assert.equal(legacy[0].freeText, false);
  assert.deepEqual(mergeQuestionCompanions([
    legacy[0], { id: 'notes', question: 'Independent', options: [], freeText: true }, legacy[1],
  ]).map(q => q.id), ['pick', 'notes', 'pick_custom']);
  assert.equal(mergeQuestionCompanions([legacy[0], { ...legacy[1], required: true }]).length, 2);
  assert.deepEqual(mergeQuestionCompanions(legacy, true), legacy, 'pending required fields keep old validation');
  assert.equal(mergeQuestionCompanions([{ ...legacy[0], required: false }, legacy[1]], true).length, 1);
});

test('typed words replace the picks of a single-choice question, the way the web sheet submits them', () => {
  const options = [{ value: 'a', label: 'Alpha' }, { value: 'b', label: 'Beta' }];
  const single: UserQuestion = { id: 'pick', question: 'Pick', freeText: true, required: true, options };
  const submit = (question: UserQuestion, selected: string[], text: string) => JSON.parse(JSON.stringify(questionAnswerValues(question, selected, text)));
  // One field cannot carry two answers to one single-choice question.
  assert.deepEqual(submit(single, ['a'], 'other words'), { pick: ['other words'] });
  assert.deepEqual(submit(single, ['a'], ''), { pick: ['a'] });
  assert.deepEqual(submit(single, [], 'other words'), { pick: ['other words'] });
  assert.deepEqual(submit(single, [], ''), { pick: [] });
  // Several choices take the picks and the typed words together.
  assert.deepEqual(submit({ ...single, multiple: true }, ['a', 'b'], 'other words'), { pick: ['a', 'b', 'other words'] });
  // Typed words with a field of their own go there; a single pick gives way to them, several stay.
  const companion: UserQuestion = { ...single, freeText: false, customFieldId: 'pick_custom' };
  assert.deepEqual(submit(companion, ['a'], 'other words'), { pick_custom: ['other words'] });
  assert.deepEqual(submit(companion, [], 'other words'), { pick_custom: ['other words'] });
  assert.deepEqual(submit(companion, ['a', 'b'], ''), { pick: ['a', 'b'] });
  assert.deepEqual(submit({ ...companion, multiple: true }, ['a', 'b'], 'other words'), { pick: ['a', 'b'], pick_custom: ['other words'] });
});

test('schema types distinguish boolean fields from literal true/false string enums', () => {
  const questions = formQuestions({ type: 'object', properties: {
    flag: { type: 'boolean' }, flag_custom: { type: 'string' },
    pick: { type: 'string', enum: ['true', 'false'] }, pick_custom: { type: 'string' },
  } }, 'Choose')!;
  assert.deepEqual(questions.map(q => q.id), ['flag', 'flag_custom', 'pick']);
  assert.equal(questions[0].customFieldId, undefined);
  assert.equal(questions[0].freeText, false);
  assert.deepEqual(mergeQuestionCompanions(questions), questions, 'modern schema decisions must not be inferred again');
  assert.equal(questions[2].customFieldId, 'pick_custom');
  assert.equal(questions[2].freeText, true);
});

test('unsupported form fields still cancel the whole form', () => {
  assert.equal(formQuestions({ type: 'object', properties: { n: { type: 'number' } } }, 'Number'), null);
  assert.equal(formQuestions({ type: 'string' }, 'Text'), null);
});
