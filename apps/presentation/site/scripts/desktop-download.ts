// Public build-time projection of scripts/desktop_release_artifacts.py's
// complete-set, manifest-last contract. This does not select updater channels.
const repository = "https://github.com/loopx-project/loopx";
const api = "https://api.github.com/repos/loopx-project/loopx/releases";
const stableTagRefs = "https://api.github.com/repos/loopx-project/loopx/git/matching-refs/tags/v";
const manifestName = "DESKTOP-SHA256SUMS";
type Asset = { name: string; url: string; digest: string };
type Candidate = { version: string; parts: number[]; assets: Asset[]; manifest: Asset };
export type DesktopDownload = { version: string; url: string };

export function desktopArtifactNames(version: string): string[] {
  return ["LoopX.app.zip", `LoopX_${version}_aarch64.dmg`,
    `LoopX_${version}_x64-setup.exe`, `LoopX_${version}_x64_en-US.msi`].sort();
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" ? value as Record<string, unknown> : {};
}

const stableTag = /^v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))$/;

function byVersionDescending(a: number[], b: number[]): number {
  return b[0] - a[0] || b[1] - a[1] || b[2] - a[2];
}

function candidates(releases: unknown): Candidate[] {
  if (!Array.isArray(releases)) throw new Error("GitHub release inventory must be an array.");
  return releases.flatMap(value => {
    const release = record(value);
    const tag = typeof release.tag_name === "string" ? release.tag_name : "";
    const match = stableTag.exec(tag);
    if (!match || release.draft !== false || release.prerelease !== false || !Array.isArray(release.assets)) return [];
    const version = match[1];
    const parts = version.split(".").map(Number);
    if (!parts.every(Number.isSafeInteger)) return [];
    const names = [...desktopArtifactNames(version), manifestName];
    const assets: Asset[] = [];
    for (const name of names) {
      const matches = release.assets.map(record).filter(asset => asset.name === name);
      const asset = matches[0];
      const url = `${repository}/releases/download/${tag}/${name}`;
      if (matches.length !== 1 || asset.state !== "uploaded" || typeof asset.size !== "number" ||
          asset.size <= 0 || asset.browser_download_url !== url ||
          typeof asset.digest !== "string" || !/^sha256:[a-f0-9]{64}$/.test(asset.digest)) return [];
      assets.push({ name, url, digest: asset.digest.slice(7) });
    }
    return [{ version, parts, assets: assets.slice(0, -1), manifest: assets.at(-1)! }];
  });
}

async function verifiedDownload(
  candidate: Candidate, readManifest: (url: string) => Promise<string>,
): Promise<DesktopDownload | null> {
  const body = await readManifest(candidate.manifest.url);
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(body)))]
    .map(byte => byte.toString(16).padStart(2, "0")).join("");
  // Compare exact bytes/order with the canonical producer; no partial manifest.
  const expected = candidate.assets.map(asset => `${asset.digest}  ${asset.name}\n`).join("");
  if (hash !== candidate.manifest.digest || body !== expected) return null;
  return { version: candidate.version,
    url: candidate.assets.find(asset => asset.name === "LoopX.app.zip")!.url };
}

const noCompleteRelease = "No complete stable desktop release is available; preserve the deployed site and retry publication.";

export async function resolveDesktopDownload(
  releases: unknown, readManifest: (url: string) => Promise<string>,
): Promise<DesktopDownload> {
  const inventory = candidates(releases).sort((a, b) => byVersionDescending(a.parts, b.parts));
  for (const candidate of inventory) {
    const download = await verifiedDownload(candidate, readManifest);
    if (download) return download;
  }
  throw new Error(noCompleteRelease);
}

export async function fetchLatestDesktopDownload(
  { token, request = fetch }: { token?: string; request?: typeof fetch } = {},
): Promise<DesktopDownload> {
  const headers: Record<string, string> = { Accept: "application/vnd.github+json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  // Bound inventory time independently of the growing release history.
  const inventoryDeadline = AbortSignal.timeout(150_000);
  const getJson = async (url: string): Promise<{ status: number; body: unknown }> => {
    if (inventoryDeadline.aborted) throw new Error("GitHub release inventory timed out; retry the site build.");
    const signal = AbortSignal.any([inventoryDeadline, AbortSignal.timeout(15_000)]);
    const response = await request(url, { headers, signal }).catch(cause => {
      throw new Error("GitHub release inventory request failed; retry the site build.", { cause });
    });
    if (response.status === 404) return { status: 404, body: null };
    if (!response.ok) throw new Error(`GitHub release inventory failed (HTTP ${response.status}); retry the site build.`);
    const body: unknown = await response.json().catch(cause => {
      throw new Error("GitHub release inventory could not be read as JSON; retry the site build.", { cause });
    });
    return { status: response.status, body };
  };
  // List stable tags rather than every release: per-commit runtime snapshot
  // prereleases grow without bound, and the release list stops at 1,000
  // entries for anonymous callers. matching-refs returns its complete result
  // in one response and ignores pagination parameters.
  const listing = await getJson(stableTagRefs);
  if (listing.status === 404) throw new Error("GitHub release inventory failed (HTTP 404); retry the site build.");
  if (!Array.isArray(listing.body)) throw new Error("GitHub release inventory must be an array.");
  const seenRefs = new Set<string>();
  const tags: { tag: string; parts: number[] }[] = [];
  for (const row of listing.body) {
    const ref = record(row).ref;
    if (typeof ref !== "string") continue;
    if (seenRefs.has(ref)) {
      throw new Error("GitHub release inventory is incomplete because the tag listing repeated a ref. Retry the site build.");
    }
    seenRefs.add(ref);
    const tag = ref.startsWith("refs/tags/") ? ref.slice("refs/tags/".length) : "";
    const match = stableTag.exec(tag);
    const parts = match?.[1].split(".").map(Number);
    if (parts?.every(Number.isSafeInteger)) tags.push({ tag, parts });
  }
  tags.sort((a, b) => byVersionDescending(a.parts, b.parts));
  const readManifest = async (url: string): Promise<string> => {
    // Never forward the API token to GitHub asset redirects or visitor browsers.
    const manifest = await request(url, { signal: AbortSignal.timeout(15_000) }).catch(cause => {
      throw new Error("Desktop manifest request failed; retry the site build.", { cause });
    });
    if (!manifest.ok) throw new Error(`Desktop manifest download failed (HTTP ${manifest.status}); retry the site build.`);
    return manifest.text().catch(cause => {
      throw new Error("Desktop manifest body could not be read; retry the site build.", { cause });
    });
  };
  // Highest version first, so the first verified release is the highest complete one.
  // A tag without a published release (404) is skipped like an incomplete release.
  for (const { tag } of tags) {
    const release = await getJson(`${api}/tags/${tag}`);
    if (release.status === 404) continue;
    for (const candidate of candidates([release.body])) {
      const download = await verifiedDownload(candidate, readManifest);
      if (download) return download;
    }
  }
  throw new Error(noCompleteRelease);
}
