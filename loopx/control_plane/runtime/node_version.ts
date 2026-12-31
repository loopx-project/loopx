export const MINIMUM_NODE_VERSION = [24, 21, 0] as const;
// Compatibility aliases pointing to the single unified Node 24 baseline.
export const EFFECT_MIN_NODE_VERSION = MINIMUM_NODE_VERSION;
export const OAR_MIN_NODE_VERSION = MINIMUM_NODE_VERSION;
const NODE_VERSION_PATTERN =
  /^v?([0-9]{1,15})\.([0-9]{1,15})\.([0-9]{1,15})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$/;
const LINUX_X86_TYPESCRIPT_V8_FLAGS = [
  "--liftoff-only",
  "--no-wasm-tier-up",
  "--no-wasm-dynamic-tiering",
] as const;

export function isSupportedNodeVersion(version: string): boolean {
  const match = NODE_VERSION_PATTERN.exec(version.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, ""));
  if (!match) return false;

  const actual = [Number(match[1]), Number(match[2]), Number(match[3])];
  for (let index = 0; index < MINIMUM_NODE_VERSION.length; index += 1) {
    const difference = actual[index] - MINIMUM_NODE_VERSION[index];
    if (difference !== 0) return difference > 0;
  }
  return match[4] === undefined;
}

export function isSupportedOarNodeVersion(version: string): boolean {
  return isSupportedNodeVersion(version);
}

export function unsupportedNodeVersionMessage(
  subject: string,
  version: string = process.versions.node,
  execPath: string = process.execPath,
): string {
  const minimum = MINIMUM_NODE_VERSION.join(".");
  const pathSuffix = execPath ? ` at ${execPath}` : "";
  return `${subject} requires Node.js ${minimum} or newer (found ${version}${pathSuffix}).`;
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
