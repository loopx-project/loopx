/** Only the query before a collapsed caret belongs to the mention; preserve the rest of the draft. */
export function mentionAt(text: string, start: number, end = start) {
  if (start !== end || start < 0 || start > text.length) return null;
  const match = /(?:^|\s)@([^\s@]*)$/.exec(text.slice(0, start));
  if (!match) return null;
  return {
    start: start - match[1].length - 1,
    end: start,
    query: match[1],
  };
}

/** Only editable mentions outside a quoted passage affect the Goal member buttons. */
export function memberMentions(text: string): Map<string, number> {
  const offsets = new Map<string, number>();
  for (const line of text.matchAll(/^.*$/gm)) {
    if (line[0].trimStart().startsWith('>')) continue;
    for (const word of line[0].matchAll(/\S+/g)) {
      if (word[0].startsWith('@')) offsets.set(word[0].slice(1), line.index + word.index);
    }
  }
  return offsets;
}

export function editMemberMention(text: string, agent: string, range: ReturnType<typeof mentionAt>) {
  const mention = '@' + agent;
  const offset = memberMentions(text).get(agent);
  if (range) {
    const head = text.slice(0, range.start);
    const tail = text.slice(range.end);
    const insert = offset !== undefined && offset !== range.start ? '' : mention + (/^\s/.test(tail) ? '' : ' ');
    return { text: head + insert + tail, caret: head.length + insert.length };
  }
  if (offset !== undefined) {
    const end = offset + mention.length;
    return { text: text.slice(0, offset) + text.slice(end + Number(text[end] === ' ')), caret: offset };
  }
  const next = text + (text && !/\s$/.test(text) ? ' ' : '') + mention + ' ';
  return { text: next, caret: next.length };
}
