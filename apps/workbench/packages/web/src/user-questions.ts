import type { UserQuestion } from './api';

/** Read old split ACP events without changing their protocol field identities. */
export function normalizeUserQuestions(questions: readonly UserQuestion[], pending = false): UserQuestion[] {
  const result: UserQuestion[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
    const companion = questions[i + 1];
    if ((!pending || q.required === false) && !q.schemaType && !q.customFieldId && q.options.length > 0 && companion?.id === `${q.id}_custom`
      && companion.options.length === 0 && companion.freeText && companion.required === false) {
      result.push({ ...q, freeText: true, customFieldId: companion.id });
      i++;
    } else {
      result.push(q);
    }
  }
  return result;
}
