import { test } from 'node:test';
import assert from 'node:assert/strict';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ClaudeAcpAdapter } from '../src/adapters/claude.js';
import { UserInputs } from '../src/user-input.js';
import type { EmittedEvent } from '../src/events.js';

const here = dirname(fileURLToPath(import.meta.url));
const fixture = [process.execPath, join(here, 'fixtures', 'fake-acp.mjs')];
const cases = [
  { prompt: 'plan-question', answers: { question_0: ['桌面和手机'] }, content: { question_0: '桌面和手机' } },
  { prompt: 'plan-question', answers: { question_0_custom: ['自定义方案'] }, content: { question_0_custom: '自定义方案' } },
  { prompt: 'plan-question', answers: { question_0: ['旧客户端方案'] }, content: { question_0_custom: '旧客户端方案' } },
  { prompt: 'plan-question', answers: { question_0: ['先做桌面'], question_0_custom: ['加上键盘操作'] }, content: { question_0: '先做桌面', question_0_custom: '加上键盘操作' } },
  { prompt: 'form-steps', answers: { question_0_custom: ['先做平板'], question_1: ['需要截图'] }, content: { question_0_custom: '先做平板', question_1: '需要截图' } },
  { prompt: 'form-steps', answers: { question_0: ['先做桌面'], question_1_custom: ['录屏即可'] }, content: { question_0: '先做桌面', question_1_custom: '录屏即可' } },
  { prompt: 'form-multiple', answers: { checks: ['unit', 'build'], checks_custom: ['人工检查'], notes: ['独立备注'] }, content: { checks: ['unit', 'build'], checks_custom: '人工检查', notes: '独立备注' } },
  { prompt: 'form-multiple', answers: { checks: ['unit', '旧验证一', 'build', '旧验证二'], checks_custom: ['新验证'] }, content: { checks: ['unit', 'build'], checks_custom: '新验证\n旧验证一\n旧验证二' } },
  { prompt: 'form-multiple', answers: { checks: ['自定义验证'] }, content: { checks_custom: '自定义验证' } },
];

const Adapter = ClaudeAcpAdapter;
{
  for (const [index, scenario] of cases.entries()) {
    test(`${Adapter.name}: companion form roundtrip ${index + 1} (${scenario.prompt})`, { timeout: 10000 }, async () => {
      const session = await new Adapter(fixture).start({ cwd: here });
      const events: EmittedEvent[] = [];
      const inputs = new UserInputs(() => {});
      try {
        const result = await session.prompt({ text: scenario.prompt, images: [] }, {
          emit: e => events.push(e), requestApproval: async () => ({ cancelled: true }),
          requestInput: request => {
            assert.equal(request.questions.some(q => q.id.endsWith('_custom')), false);
            assert.ok(request.questions[0].customFieldId);
            if (scenario.prompt === 'form-steps') {
              assert.deepEqual(request.questions.map(q => q.id), ['question_0', 'question_1']);
              assert.deepEqual(request.questions.map(q => q.customFieldId), ['question_0_custom', 'question_1_custom']);
              assert.deepEqual(request.questions.map(q => q.question), ['先做哪一端', '要不要截图']);
            }
            const promise = inputs.request('thread', 'turn', request);
            inputs.answer(inputs.listPending()[0].inputId, { answers: scenario.answers });
            return promise;
          },
        });
        assert.equal(result.stopReason, 'end_turn');
        const reply = events.filter(e => e.type === 'message.delta').map(e => e.data.text).join('');
        const answer = JSON.parse(reply.slice('answer:'.length, reply.lastIndexOf(';mode:')));
        assert.deepEqual(answer, { action: 'accept', content: scenario.content });
      } finally { await session.close(); }
    });
  }
  test(`${Adapter.name}: cancelled companion form stays cancelled`, { timeout: 10000 }, async () => {
    const session = await new Adapter(fixture).start({ cwd: here });
    const events: EmittedEvent[] = [];
    try {
      await session.prompt({ text: 'plan-question', images: [] }, {
        emit: e => events.push(e), requestApproval: async () => ({ cancelled: true }),
        requestInput: async () => ({ cancelled: true }),
      });
      assert.match(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), /answer:\{"action":"cancel"\}/);
    } finally { await session.close(); }
  });
}
