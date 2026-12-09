declare global {
  interface Window {
    takeLoopxStartupRead?: (path: string, token?: string, signal?: AbortSignal) => Promise<Response | null>;
  }
}

/** Bootstrap reads are single-use. Refreshes and Goal switches take the original API path. */
export async function takeLoopxStartupRead(path: string, token?: string, signal?: AbortSignal): Promise<Response | null> {
  if (typeof window === 'undefined' || !window.takeLoopxStartupRead) return null;
  const response = await window.takeLoopxStartupRead(path, token, signal);
  if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError');
  return response;
}
