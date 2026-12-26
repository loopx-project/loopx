import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT_SNAPSHOT_MANIFEST = "effect_runtime_snapshot_methods.json";
const DOMAIN_SNAPSHOT_MANIFEST = "effect_snapshot_methods.json";

function readSnapshotMethodList(filePath: string, label: string): string[] {
  const parsed: unknown = JSON.parse(readFileSync(filePath, "utf8"));
  if (!Array.isArray(parsed)) {
    throw new Error(`${label} must be a JSON array of method names`);
  }
  const methods: string[] = [];
  for (const item of parsed) {
    if (typeof item !== "string" || item.trim() === "") {
      throw new Error(`${label} entries must be non-empty strings`);
    }
    methods.push(item);
  }
  return methods;
}

/** Discover root and domain-owned snapshot transport declarations in deterministic order. */
export function loadLocalSnapshotMethods(
  controlPlaneRoot: string = dirname(fileURLToPath(import.meta.url)),
): ReadonlySet<string> {
  const manifests: Array<{ label: string; path: string }> = [];
  const rootManifest = join(controlPlaneRoot, ROOT_SNAPSHOT_MANIFEST);
  if (existsSync(rootManifest)) {
    manifests.push({ label: ROOT_SNAPSHOT_MANIFEST, path: rootManifest });
  }
  const subdirs = readdirSync(controlPlaneRoot, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && entry.name !== "__pycache__" && entry.name !== "node_modules")
    .map((entry) => entry.name)
    .sort();
  for (const subdir of subdirs) {
    const candidate = join(controlPlaneRoot, subdir, DOMAIN_SNAPSHOT_MANIFEST);
    if (existsSync(candidate)) {
      manifests.push({ label: `${subdir}/${DOMAIN_SNAPSHOT_MANIFEST}`, path: candidate });
    }
  }
  const declared = new Set<string>();
  for (const manifest of manifests) {
    for (const method of readSnapshotMethodList(manifest.path, manifest.label)) {
      if (declared.has(method)) {
        throw new Error(`duplicate local snapshot method declaration: ${method} (${manifest.label})`);
      }
      declared.add(method);
    }
  }
  return declared;
}

// Transport eligibility stays shared with the caller. The selected handler owns authority.
export const LOCAL_SNAPSHOT_METHODS: ReadonlySet<string> = loadLocalSnapshotMethods();
