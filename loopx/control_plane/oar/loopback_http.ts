/**
 * Declared loopback-only HTTP transport owner for OAR Session Host callbacks.
 *
 * Refuses any non-loopback target URL so internal MCP callbacks and scripted
 * test harnesses can never reach external hosts.
 */

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

export interface LoopbackPostResult {
  readonly ok: boolean;
  readonly status: number;
  readonly text: string;
  readonly headers: Readonly<Record<string, string>>;
}

export function assertLoopbackHttpUrl(rawUrl: string | URL): URL {
  const parsed = rawUrl instanceof URL ? rawUrl : new URL(rawUrl);
  if (parsed.protocol !== "http:" || !LOOPBACK_HOSTS.has(parsed.hostname)) {
    throw new Error("OAR loopback HTTP transport requires an http://127.0.0.1 loopback URL");
  }
  return parsed;
}

export async function postLoopbackJson(
  rawUrl: string | URL,
  options: {
    readonly headers?: Readonly<Record<string, string>>;
    readonly body: unknown;
    readonly signal?: AbortSignal;
  },
): Promise<LoopbackPostResult> {
  const target = assertLoopbackHttpUrl(rawUrl);
  const response = await fetch(target, {
    method: "POST",
    redirect: "error",
    headers: {
      "content-type": "application/json",
      ...(options.headers ?? {}),
    },
    body: JSON.stringify(options.body),
    ...(options.signal ? { signal: options.signal } : {}),
  });
  const text = await response.text();
  const headers: Record<string, string> = {};
  response.headers.forEach((value, key) => {
    headers[key.toLowerCase()] = value;
  });
  return {
    ok: response.ok,
    status: response.status,
    text,
    headers,
  };
}
