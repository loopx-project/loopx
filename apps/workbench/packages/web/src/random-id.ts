/**
 * Generate a UUID v4 that works outside secure contexts (for example HTTP LAN pages on iOS Safari)
 * where `crypto.randomUUID` is unavailable.
 */
export function randomUuid(): string {
  const c = typeof globalThis !== 'undefined' ? globalThis.crypto : undefined;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  if (c && typeof c.getRandomValues === 'function') {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    bytes[6] = (bytes[6]! & 0x0f) | 0x40;
    bytes[8] = (bytes[8]! & 0x3f) | 0x80;
    const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  const timeHex = Date.now().toString(16).padStart(12, '0').slice(-12);
  const rand = () => Math.floor(Math.random() * 0x10000).toString(16).padStart(4, '0');
  const variant = (0x8000 | Math.floor(Math.random() * 0x4000)).toString(16);
  return `${timeHex.slice(0, 8)}-${timeHex.slice(8, 12)}-4${rand().slice(1)}-${variant}-${rand()}${rand()}${rand()}`;
}
