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
