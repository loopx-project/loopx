// Python str.split() and isspace() recognize exactly 29 Unicode whitespace
// code points. ECMAScript \s omits U+001C..U+001F and U+0085 while including
// U+FEFF, which Python treats as content. Keep this pure boundary usable by
// both authority rules and browser inputs without importing server IO.
export function isPythonWhitespaceCode(code: number): boolean {
  if (code <= 0x20) {
    return code === 0x20 || (code >= 0x09 && code <= 0x0d) || code >= 0x1c;
  }
  if (code > 0x3000) return false;
  return (
    code === 0x85 ||
    code === 0xa0 ||
    code === 0x1680 ||
    (code >= 0x2000 && code <= 0x200a) ||
    code === 0x2028 ||
    code === 0x2029 ||
    code === 0x202f ||
    code === 0x205f ||
    code === 0x3000
  );
}

/** Strip exactly the characters removed by Python str.strip(). */
export function stripPythonWhitespace(value: string): string {
  const len = value.length;
  if (len === 0) return "";
  let start = 0;
  while (start < len && isPythonWhitespaceCode(value.charCodeAt(start))) {
    start += 1;
  }
  if (start === len) return "";
  let end = len;
  while (end > start && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return start === 0 && end === len ? value : value.slice(start, end);
}

/** Match Python's ``" ".join(str(value).strip().split())`` text compaction. */
export function compactPythonWhitespace(value: string): string {
  const len = value.length;
  if (len === 0) return "";
  let start = 0;
  while (start < len && isPythonWhitespaceCode(value.charCodeAt(start))) {
    start += 1;
  }
  if (start === len) return "";
  let end = len;
  while (end > start && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  let out = "";
  let segStart = start;
  let i = start;
  while (i < end) {
    const code = value.charCodeAt(i);
    if (isPythonWhitespaceCode(code)) {
      if (code === 0x20 && i + 1 < end && !isPythonWhitespaceCode(value.charCodeAt(i + 1))) {
        i += 1;
        continue;
      }
      out += value.slice(segStart, i) + " ";
      i += 1;
      while (i < end && isPythonWhitespaceCode(value.charCodeAt(i))) {
        i += 1;
      }
      segStart = i;
    } else {
      i += 1;
    }
  }
  if (out.length === 0) {
    return start === 0 && end === len ? value : value.slice(start, end);
  }
  return segStart < end ? out + value.slice(segStart, end) : out;
}

/** Match Python's bool(str(value).strip()) presence contract. */
export function hasPythonNonWhitespaceText(value: string): boolean {
  const len = value.length;
  for (let i = 0; i < len; i += 1) {
    if (!isPythonWhitespaceCode(value.charCodeAt(i))) return true;
  }
  return false;
}

/** Python len() counts Unicode code points after the write normalizer runs. */
export function compactPythonTextLength(value: string): number {
  const compacted = compactPythonWhitespace(value);
  const len = compacted.length;
  for (let i = 0; i < len; i += 1) {
    const code = compacted.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdfff) {
      return Array.from(compacted).length;
    }
  }
  return len;
}
