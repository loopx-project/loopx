/** Prefer an admitted task title when a saved host prompt carries a typed Turn request. */
export function collapsedMessagePreview(text: string): string {
  let display = text;
  for (const line of text.split('\n')) {
    if (!line.startsWith('{') || !line.includes('"loopx_turn_model_context_v0"')) continue;
    try {
      const request = JSON.parse(line);
      const task = request?.task_context?.selected_todo?.text;
      if (request?.schema_version === 'loopx_turn_model_context_v0' && typeof task === 'string' && task.trim()) {
        display = task.trim();
        break;
      }
    } catch {
      // Historical or partial transcripts keep their original text preview.
    }
  }
  return display.length > 180 ? display.slice(0, 180).trimEnd() + '…' : display;
}

/** Only an entire, typed Turn result has a separate human-facing summary. */
export function turnResultSummary(text: string): string | null {
  const value = text.trim();
  if (!value.startsWith('{') || !value.endsWith('}')) return null;
  try {
    const result = JSON.parse(value);
    if (result.schema_version === 'loopx_turn_result_v0' && typeof result.result_kind === 'string'
      && result.result_kind.trim() && typeof result.summary === 'string' && result.summary.trim()) {
      return result.summary.trim();
    }
  } catch {
    // Ordinary chat, including partial or malformed JSON, keeps its original rendering.
  }
  return null;
}
