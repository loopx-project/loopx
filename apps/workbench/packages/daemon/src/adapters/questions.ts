import type { UserQuestion } from './types.js';

/** Codex and zcode expose native question lists, with different option value conventions. */
export function nativeQuestions(questions: any): UserQuestion[] {
  if (!Array.isArray(questions)) return [];
  return questions.filter(q => typeof q?.question === 'string').map((q, i) => ({
    id: String(q.id ?? i), question: q.question, header: q.header,
    options: (Array.isArray(q.options) ? q.options : []).filter((o: any) => typeof o?.label === 'string').map((o: any) => ({ value: String(o.value ?? o.label), label: o.label, description: o.description })),
    multiple: q.multiSelect === true, freeText: true,
  }));
}

/** Read legacy split typed events by adjacent structure, without inferring schema types from values. */
export function mergeQuestionCompanions(questions: UserQuestion[], pending = false): UserQuestion[] {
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

/**
 * What one question submits for picked options together with typed words, the way the web sheet
 * submits it: typed words replace the picks of a single-choice question. Several picks and typed
 * words are all kept for a multiple-choice question, and go to separate fields when the words have
 * a companion field of their own.
 */
export function questionAnswerValues(question: UserQuestion, selected: readonly string[], text: string): Record<string, string[]> {
  if (question.customFieldId) {
    return {
      ...(selected.length && (question.multiple || !text) ? { [question.id]: [...selected] } : {}),
      ...(text ? { [question.customFieldId]: [text] } : {}),
    };
  }
  return { [question.id]: text ? (question.multiple ? [...selected, text] : [text]) : [...selected] };
}

/** Keep independent schema fields intact; only optional plain string companions share a question. */
export function formQuestions(schema: any, message: string): UserQuestion[] | null {
  if (schema?.type !== 'object' || !schema.properties) return null;
  const result: UserQuestion[] = [];
  for (const [id, field] of Object.entries(schema.properties) as Array<[string, any]>) {
    if (field.type !== 'string' && field.type !== 'array' && field.type !== 'boolean') return null;
    const choices = field.type === 'array' ? field.items : field;
    const enums = choices?.oneOf ?? choices?.anyOf;
    const options = field.type === 'boolean' ? [{ value: 'true', label: '是' }, { value: 'false', label: '否' }]
      : Array.isArray(enums) ? enums.map((o: any) => ({ value: String(o.const), label: String(o.title ?? o.const), description: o.description }))
      : Array.isArray(choices?.enum) ? choices.enum.map((v: string) => ({ value: String(v), label: String(v) })) : [];
    const customId = `${id}_custom`;
    const companion = schema.properties[customId];
    const customFieldId = field.type !== 'boolean' && options.length && companion?.type === 'string'
      && !companion.enum && !companion.oneOf && !companion.anyOf && !(schema.required ?? []).includes(customId)
      ? customId : undefined;
    result.push({ id, schemaType: field.type, question: field.description || field.title || message, header: field.title,
      options, multiple: field.type === 'array', freeText: Boolean(customFieldId) || field.type === 'string' && !options.length,
      ...(customFieldId ? { customFieldId } : {}), required: (schema.required ?? []).includes(id) });
  }
  const companionIds = new Set(result.map(q => q.customFieldId).filter(Boolean));
  return result.filter(q => !companionIds.has(q.id));
}
