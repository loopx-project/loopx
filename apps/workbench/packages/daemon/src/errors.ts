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
  const match = /(?:^\s*|\b(?:http(?:\/\d(?:\.\d)?)?|status(?:[ _-]?code)?|error|response|returned)(?:\s*[:=]\s*|\s+))([45]\d{2})\b(?!\s*(?:ms|milliseconds?|seconds?|s|bytes?)\b)/i.exec(message);
  return match ? Number(match[1]) : undefined;
}
