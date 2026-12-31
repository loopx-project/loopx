export const SAFE_LARK_PROFILE_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export function isValidLarkProfile(profile: string): boolean {
  return SAFE_LARK_PROFILE_RE.test(profile);
}

export function normalizeLarkProfile(profile?: string | null): string | undefined {
  if (profile === undefined || profile === null) return undefined;
  const trimmed = profile.trim();
  if (!trimmed) return undefined;
  if (!isValidLarkProfile(trimmed)) throw new Error("invalid_lark_profile");
  return trimmed;
}

/** Settings accept an empty name for the CLI default. Limit raw input before trimming. */
export function isValidLarkProfileDraft(value: unknown): value is string | undefined {
  return value === undefined || (typeof value === "string" && value.length <= 64 && (!value.trim() || isValidLarkProfile(value.trim())));
}
