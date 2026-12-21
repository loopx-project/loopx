import { STATUS_CODES } from 'node:http';

/** An error that maps to an HTTP status. Thrown anywhere below the HTTP layer. */
export class HttpError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** Sent along with the message, for an error the page handles itself instead of just showing. */
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

/** Prefer a transport status. In prose, require a status position, never a duration or request ID. */
export function errorHttpStatus(message: string, status?: unknown): number | undefined {
  const explicit = String(status ?? '').trim();
  if (/^[45]\d{2}$/.test(explicit)) return Number(explicit);
  const match = /(?:^\s*|\b(?:http(?:\/\d(?:\.\d)?)?|(?:status|error)(?:[ _-]?code)?|response|returned)(?:\s*[:=]\s*|\s+))([45]\d{2})\b(?!\.\d|\s*(?:ms|milliseconds?|seconds?|s|bytes?)\b)/i.exec(message);
  if (match) return Number(match[1]);
  // Match the reason itself, independent of any following provider details.
  // RFC 2616, 7231 and 9110 use different names for 413.
  for (const match of message.matchAll(/[:(]\s*([45]\d{2})\s+/g)) {
    const code = match[1]!;
    const reasons = code === '413'
      ? ['Request Entity Too Large', 'Payload Too Large', 'Content Too Large']
      : [STATUS_CODES[code]];
    const start = match.index + match[0].length;
    for (const reason of reasons) {
      if (!reason) continue;
      const end = start + reason.length;
      if (message.slice(start, end).toLowerCase() === reason.toLowerCase() &&
          !/\w/.test(message.charAt(end))) return Number(code);
    }
  }
  return undefined;
}
