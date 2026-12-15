import assert from 'node:assert/strict';
import { test } from 'node:test';
import { setLocale } from '../src/i18n';
import { formatLoopxErrorMessage, LoopxError, previewGoal } from '../src/loopx/launch';

const INTERNAL_FIELD_TOKENS = [
  'initial_todos',
  'completion_criteria',
  'execution_boundary',
  'stop_condition',
  'heartbeat.timezone',
  'preview.normalized_parameters',
  'workspace_path',
  'goal_id',
];

test('formatLoopxErrorMessage translates Core bounded visible text errors in zh, en, and ja without leaking internal keys', () => {
  try {
    const cases = [
      { raw: 'initial_todos must be bounded visible text', zh: /初始待办.*400/, en: /Initial task.*400/i, ja: /初期タスク.*400/ },
      { raw: 'title must be bounded visible text', zh: /目标标题.*200/, en: /Goal title.*200/i, ja: /目標タイトル.*200/ },
      { raw: 'summary must be bounded visible text', zh: /目标摘要/, en: /Goal summary/i, ja: /目標の要約/ },
      { raw: 'objective must be bounded visible text', zh: /目标内容.*1000/, en: /Goal objective.*1,000/i, ja: /目標の内容.*1,000/ },
      { raw: 'completion_criteria must be bounded visible text', zh: /完成条件.*1000/, en: /Completion criteria.*1,000/i, ja: /完了条件.*1,000/ },
      { raw: 'execution_boundary must be bounded visible text', zh: /执行边界.*1000/, en: /Execution boundary.*1,000/i, ja: /実行の境界.*1,000/ },
      { raw: 'stop_condition must be bounded visible text', zh: /停止条件/, en: /Stop condition/i, ja: /停止条件/ },
      { raw: 'heartbeat.timezone must be bounded visible text', zh: /输入内容过长|隐藏控制字符/, en: /Input is too long|control characters/i, ja: /入力内容が長すぎる|制御文字/ },
      { raw: 'preview.normalized_parameters.objective must contain bounded public-safe text', zh: /输入内容过长|隐藏控制字符/, en: /Input is too long|control characters/i, ja: /入力内容が長すぎる|制御文字/ },
      { raw: 'preview.normalized_parameters.objective contains sensitive material', zh: /敏感信息/, en: /sensitive information/i, ja: /機密情報/ },
      { raw: 'objective is required', zh: /目标内容/, en: /goal objective/i, ja: /目標の内容/ },
      { raw: 'objective is too long', zh: /目标内容过长/, en: /Goal objective is too long/i, ja: /目標の内容が長すぎます/ },
      { raw: 'cwd does not exist', zh: /工作目录不存在/, en: /workspace directory does not exist/i, ja: /作業ディレクトリが存在しません/ },
      { raw: 'cwd is not in the allowed workdirs', zh: /允许的工作区范围/, en: /outside the allowed workspaces/i, ja: /許可されたワークスペースの範囲外/ },
      { raw: 'goal_id already exists in the active LoopX registry', zh: /已存在/, en: /already exists/i, ja: /すでに存在します/ },
      { raw: 'completion_criteria require the Goal\'s selected Agent', zh: /Agent/, en: /Select an Agent/i, ja: /Agent/ },
    ] as const;

    for (const locale of ['zh', 'en', 'ja'] as const) {
      setLocale(locale);
      for (const item of cases) {
        const formatted = formatLoopxErrorMessage(item.raw, 'loopx_core_error');
        assert.match(formatted, item[locale], `[${locale}] ${item.raw} -> ${formatted}`);
        assert.notEqual(formatted, item.raw, `[${locale}] should localize ${item.raw}`);
        for (const token of INTERNAL_FIELD_TOKENS) {
          assert.equal(formatted.includes(token), false, `[${locale}] must not leak internal key ${token} in: ${formatted}`);
        }
      }
    }
  } finally {
    setLocale('zh');
  }
});

test('formatLoopxErrorMessage leaves ordinary readable errors unchanged and previewGoal preserves LoopxError metadata', async (context) => {
  try {
    setLocale('zh');
    assert.equal(formatLoopxErrorMessage('这个目录还没有授权', 'workspace_not_granted'), '这个目录还没有授权');
    for (const ordinary of ['Apply denied', 'loopx core unavailable', '这个目录还没有授权', '这份预览已失效，请重新预览', 'HTTP 503']) {
      assert.equal(formatLoopxErrorMessage(ordinary), ordinary);
    }

    context.mock.method(globalThis, 'fetch', async () =>
      Response.json(
        {
          error: 'initial_todos must be bounded visible text',
          code: 'loopx_core_error',
          candidates: [{ title: 'loopx' }],
        },
        { status: 409 },
      ),
    );
    const err = await previewGoal('tok', {
      agent: 'codex',
      cwd: '/repo',
      permission: 'workspace_auto',
      objective: 'test',
    }).catch((cause: unknown) => cause);

    assert.ok(err instanceof LoopxError);
    assert.equal(err.status, 409);
    assert.equal(err.code, 'loopx_core_error');
    assert.deepEqual(err.candidates, [{ title: 'loopx' }]);
    assert.match(err.message, /初始待办/);
    assert.equal(err.message.includes('initial_todos'), false);
  } finally {
    setLocale('zh');
  }
});
