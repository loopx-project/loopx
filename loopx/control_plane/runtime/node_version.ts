export const EFFECT_MIN_NODE_VERSION = [22, 22, 3] as const;
export const OAR_MIN_NODE_VERSION = [24, 21, 0] as const;
export const MINIMUM_NODE_VERSION = EFFECT_MIN_NODE_VERSION;
const NODE_VERSION_PATTERN = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/;
const LINUX_X86_TYPESCRIPT_V8_FLAGS = [
  "--liftoff-only",
  "--no-wasm-tier-up",
  "--no-wasm-dynamic-tiering",
] as const;

export function isSupportedNodeVersion(
  version: string,
  minVersion: readonly [number, number, number] = EFFECT_MIN_NODE_VERSION,
): boolean {
  const match = NODE_VERSION_PATTERN.exec(version);
  if (!match) return false;

  const actual = [Number(match[1]), Number(match[2]), Number(match[3])];
  for (let index = 0; index < minVersion.length; index += 1) {
    const difference = actual[index] - minVersion[index];
    if (difference !== 0) return difference > 0;
  }
  return match[4] === undefined;
}

export function isSupportedOarNodeVersion(version: string): boolean {
  return isSupportedNodeVersion(version, OAR_MIN_NODE_VERSION);
}

export function nodeTypescriptFlags(
  platform: string = process.platform,
  arch: string = process.arch,
): string[] {
  if (platform === "linux" && (arch === "x64" || arch === "amd64")) {
    return [...LINUX_X86_TYPESCRIPT_V8_FLAGS];
  }
  return [];
}
