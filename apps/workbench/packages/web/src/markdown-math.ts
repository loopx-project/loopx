import type { Options as KatexOptions } from 'rehype-katex';
import remarkMath from 'remark-math';
import type { Processor } from 'unified';

type Code = number | null;
type State = (code: Code) => State | undefined;

interface Token {
  type: string;
}

interface Effects {
  enter(type: string): Token;
  exit(type: string): Token;
  consume(code: Code): void;
  attempt(construct: Construct, ok: State, nok: State): State;
}

interface TokenizeContext {
  events: Array<[string, Token, unknown]>;
}

interface Construct {
  name?: string;
  concrete?: boolean;
  previous?(this: TokenizeContext, code: Code): boolean;
  tokenize(this: TokenizeContext, effects: Effects, ok: State, nok: State): State;
}

interface CompileContext {
  buffer(): void;
  resume(): string;
  enter(node: Record<string, unknown>, token: Token): void;
  exit(token: Token): void;
  config: {
    enter: { data(this: CompileContext, token: Token): void };
    exit: { data(this: CompileContext, token: Token): void };
  };
  stack: Array<Record<string, unknown>>;
}

const isLineEnding = (code: Code): boolean => code !== null && code < -2;
const isSpace = (code: Code): boolean => code === -2 || code === -1 || code === 32;
const isDigit = (code: Code): boolean => code !== null && code >= 48 && code <= 57;
const isAsciiWord = (code: Code): boolean =>
  code !== null && ((code >= 65 && code <= 90) || (code >= 97 && code <= 122) || code === 95);

/**
 * KaTeX rendering options shared across the Markdown pipeline:
 * - `strict: false` allows CJK and Unicode punctuation (e.g. `\text{–}`) without
 *   console warnings or parse failures;
 * - `trust: false` keeps untrusted macros such as `\href{javascript:...}` disabled;
 * - `errorColor` matches the danger theme token in both light and dark modes.
 */
export const KATEX_OPTIONS: KatexOptions = {
  strict: false,
  trust: false,
  errorColor: 'var(--danger)',
};

/**
 * Single-line display math (`$$ E = mc^2 $$` standing alone on a line). Multi-line `$$\n...\n$$`
 * and mid-sentence `$$...$$` fall through to `remark-math`'s built-in handlers.
 */
const singleLineDollarFlow: Construct = {
  name: 'workbenchSingleLineDollarFlow',
  concrete: true,
  tokenize(effects, ok, nok) {
    let openCount = 0;
    let closeCount = 0;
    let escaped = false;
    let hasNonSpace = false;

    const start: State = (code) => {
      if (code !== 36) return nok(code);
      effects.enter('workbenchDisplayMath');
      effects.enter('workbenchDisplayMathSequence');
      return open(code);
    };

    const open: State = (code) => {
      if (code === 36) {
        openCount++;
        if (openCount > 2) return nok(code);
        effects.consume(code);
        return open;
      }
      if (openCount !== 2 || code === null || isLineEnding(code)) return nok(code);
      effects.exit('workbenchDisplayMathSequence');
      effects.enter('workbenchDisplayMathData');
      return body(code);
    };

    const body: State = (code) => {
      if (code === null || isLineEnding(code)) return nok(code);
      if (escaped) {
        escaped = false;
        if (!isSpace(code)) hasNonSpace = true;
        effects.consume(code);
        return body;
      }
      if (code === 92) {
        escaped = true;
        hasNonSpace = true;
        effects.consume(code);
        return body;
      }
      if (code === 36) {
        if (!hasNonSpace) return nok(code);
        effects.exit('workbenchDisplayMathData');
        effects.enter('workbenchDisplayMathSequence');
        closeCount = 0;
        return close(code);
      }
      if (!isSpace(code)) hasNonSpace = true;
      effects.consume(code);
      return body;
    };

    const close: State = (code) => {
      if (code === 36) {
        closeCount++;
        if (closeCount > 2) return nok(code);
        effects.consume(code);
        return close;
      }
      if (closeCount !== 2) return nok(code);
      effects.exit('workbenchDisplayMathSequence');
      return trailingSpace(code);
    };

    const trailingSpace: State = (code) => {
      if (isSpace(code)) {
        effects.enter('space');
        effects.consume(code);
        effects.exit('space');
        return trailingSpace;
      }
      if (code === null || isLineEnding(code)) {
        effects.exit('workbenchDisplayMath');
        return ok(code);
      }
      return nok(code);
    };

    return start;
  },
};

/**
 * Single-dollar inline math (`$...$`) with Pandoc/GitHub currency and shell-variable guards:
 * - Opening `$` cannot be followed by whitespace, a line ending, or another `$` (`$$` falls through).
 * - Closing `$` cannot be preceded by whitespace or followed by an ASCII digit (`$5-$10`, `$5 to $10`).
 * - Shell variable joins like `$HOME/$USER` or `$PATH:$HOME` are rejected.
 * - Does not span line breaks so an unclosed `$` on one line cannot swallow later lines while streaming.
 */
const guardedSingleDollar: Construct = {
  name: 'workbenchGuardedSingleDollar',
  previous(code) {
    return code !== 36 || this.events[this.events.length - 1]?.[1].type === 'characterEscape';
  },
  tokenize(effects, ok, nok) {
    let escaped = false;
    let lastCode: Code = null;

    const start: State = (code) => {
      if (code !== 36) return nok(code);
      effects.enter('mathText');
      effects.enter('mathTextSequence');
      effects.consume(code);
      effects.exit('mathTextSequence');
      return afterOpen;
    };

    const afterOpen: State = (code) => {
      if (code === null || code === 36 || code === 96 || isSpace(code) || isLineEnding(code)) return nok(code);
      effects.enter('mathTextData');
      return data(code);
    };

    const data: State = (code) => {
      if (code === null || code === 96 || isLineEnding(code)) return nok(code);
      if (escaped) {
        escaped = false;
        lastCode = code;
        effects.consume(code);
        return data;
      }
      if (code === 92) {
        escaped = true;
        lastCode = code;
        effects.consume(code);
        return data;
      }
      if (code === 36) {
        if (isSpace(lastCode)) return nok(code);
        effects.exit('mathTextData');
        effects.enter('mathTextSequence');
        effects.consume(code);
        effects.exit('mathTextSequence');
        effects.exit('mathText');
        return afterClose;
      }
      lastCode = code;
      effects.consume(code);
      return data;
    };

    const afterClose: State = (code) => {
      if (isDigit(code)) return nok(code);
      if ((lastCode === 44 || lastCode === 47 || lastCode === 58 || lastCode === 61) && isAsciiWord(code)) {
        return nok(code);
      }
      return ok(code);
    };

    return start;
  },
};

function makeBackslashClose(closeChar: number, seqType: string): Construct {
  return {
    tokenize(effects, ok, nok) {
      const first: State = (code) => {
        if (code !== 92) return nok(code);
        effects.enter(seqType);
        effects.consume(code);
        return second;
      };
      const second: State = (code) => {
        if (code !== closeChar) return nok(code);
        effects.consume(code);
        effects.exit(seqType);
        return ok(code);
      };
      return first;
    },
  };
}

function makeLatexDelimiter(openChar: number, closeChar: number, display: boolean): Construct {
  const containerType = display ? 'workbenchInlineDisplayMath' : 'mathText';
  const seqType = display ? 'workbenchDisplayMathSequence' : 'mathTextSequence';
  const dataType = display ? 'workbenchDisplayMathData' : 'mathTextData';
  const closeConstruct = makeBackslashClose(closeChar, seqType);

  return {
    name: display ? 'workbenchLatexBracketMath' : 'workbenchLatexParenMath',
    tokenize(effects, ok, nok) {
      let inData = false;
      let hasContent = false;

      const start: State = (code) => {
        if (code !== 92) return nok(code);
        effects.enter(containerType);
        effects.enter(seqType);
        effects.consume(code);
        return openSecond;
      };

      const openSecond: State = (code) => {
        if (code !== openChar) return nok(code);
        effects.consume(code);
        effects.exit(seqType);
        return between;
      };

      const between: State = (code) => {
        if (code === null) return nok(code);
        if (isLineEnding(code)) {
          if (inData) {
            effects.exit(dataType);
            inData = false;
          }
          effects.enter('lineEnding');
          effects.consume(code);
          effects.exit('lineEnding');
          return between;
        }
        if (code === 92) {
          if (inData) {
            effects.exit(dataType);
            inData = false;
          }
          return effects.attempt(closeConstruct, finish, consumeBackslash)(code);
        }
        if (!inData) {
          effects.enter(dataType);
          inData = true;
        }
        if (!isSpace(code)) hasContent = true;
        effects.consume(code);
        return between;
      };

      const consumeBackslash: State = (code) => {
        if (code !== 92) return nok(code);
        if (!inData) {
          effects.enter(dataType);
          inData = true;
        }
        hasContent = true;
        effects.consume(code);
        return afterContentBackslash;
      };

      const afterContentBackslash: State = (code) => {
        if (code === null) return nok(code);
        if (isLineEnding(code)) {
          if (inData) {
            effects.exit(dataType);
            inData = false;
          }
          effects.enter('lineEnding');
          effects.consume(code);
          effects.exit('lineEnding');
          return between;
        }
        // Consumes the escaped char (including `\\`) as TeX data so `\\)` never closes `\(...\)`.
        effects.consume(code);
        return between;
      };

      const finish: State = (code) => {
        if (!hasContent) return nok(code);
        effects.exit(containerType);
        return ok(code);
      };

      return start;
    },
  };
}

/** Standard LaTeX backslash delimiters: `\(...\)` (inline) and `\[...\]` (display). */
const latexParenMath = makeLatexDelimiter(40, 41, false);
const latexBracketMath = makeLatexDelimiter(91, 93, true);

function latexMathFromMarkdown() {
  function enterBlockDisplay(this: CompileContext, token: Token) {
    const code = {
      type: 'element',
      tagName: 'code',
      properties: { className: ['language-math', 'math-display'] },
      children: [] as Array<{ type: string; value: string }>,
    };
    this.enter(
      {
        type: 'math',
        meta: null,
        value: '',
        data: { hName: 'pre', hChildren: [code] },
      },
      token,
    );
    this.buffer();
  }

  function exitBlockDisplay(this: CompileContext, token: Token) {
    const data = this.resume().trim();
    const node = this.stack[this.stack.length - 1]!;
    this.exit(token);
    node.value = data;
    const hChildren = (node.data as { hChildren: Array<{ children: Array<{ type: string; value: string }> }> }).hChildren;
    hChildren[0]!.children.push({ type: 'text', value: data });
  }

  function enterInlineDisplay(this: CompileContext, token: Token) {
    this.enter(
      {
        type: 'inlineMath',
        value: '',
        data: {
          hName: 'code',
          hProperties: { className: ['language-math', 'math-display'] },
          hChildren: [] as Array<{ type: string; value: string }>,
        },
      },
      token,
    );
    this.buffer();
  }

  function exitInlineDisplay(this: CompileContext, token: Token) {
    const data = this.resume().trim();
    const node = this.stack[this.stack.length - 1]!;
    this.exit(token);
    node.value = data;
    const hChildren = (node.data as { hChildren: Array<{ type: string; value: string }> }).hChildren;
    hChildren.push({ type: 'text', value: data });
  }

  function exitData(this: CompileContext, token: Token) {
    this.config.enter.data.call(this, token);
    this.config.exit.data.call(this, token);
  }

  return {
    enter: {
      workbenchDisplayMath: enterBlockDisplay,
      workbenchInlineDisplayMath: enterInlineDisplay,
    },
    exit: {
      workbenchDisplayMath: exitBlockDisplay,
      workbenchInlineDisplayMath: exitInlineDisplay,
      workbenchDisplayMathData: exitData,
    },
  };
}

/**
 * Remark plugin for LaTeX math in Workbench:
 * - Multi-line and single-line `$$...$$` display math, plus mid-sentence `$$...$$`;
 * - Guarded single-dollar `$...$` inline math (won't corrupt `$5-$10`, `$5 to $10`, `$HOME/$USER`);
 * - Standard LaTeX `\(...\)` inline and `\[...\]` display delimiters.
 */
export function remarkLatexMath(this: Processor): undefined {
  const self = this as unknown as Parameters<typeof remarkMath.call>[0];
  remarkMath.call(self, { singleDollarTextMath: false });
  const data = this.data() as {
    micromarkExtensions?: unknown[];
    fromMarkdownExtensions?: unknown[];
  };
  (data.micromarkExtensions ??= []).push({
    flow: { 36: singleLineDollarFlow },
    text: {
      36: guardedSingleDollar,
      92: [latexParenMath, latexBracketMath],
    },
  });
  (data.fromMarkdownExtensions ??= []).push(latexMathFromMarkdown());
  return undefined;
}
