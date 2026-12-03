/** The declared authoritative and proxy profiles use Explore's exact comparison dimensions. */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, type JsonObject} from "../runtime_decode.ts";
import {isExploreEvidenceRef} from "../capabilities/explore_evidence_ref.ts";

export type WorkYardstickProfile = {metric: string; unit: string; higher_is_better: boolean;
  comparison_scope: string; input_revision: string; evaluation_ref: string};
export function yardstickObject(value: unknown, fields: string[], label: string): JsonObject {
  const row = requireJsonObject(value, label);
  if (Object.keys(row).some(key => !fields.includes(key)) || fields.some(key => !Object.hasOwn(row, key))) {
    throw new EffectRuntimeRequestError(`${label} fields are missing or unsupported`);
  }
  return row;
}
export function yardstickText(value: unknown, label: string, limit = 240): string {
  if (typeof value !== "string" || !value.trim() || value.length > limit || /[\u0000-\u001f]/.test(value)) {
    throw new EffectRuntimeRequestError(`${label} requires bounded single-line text`);
  }
  return value.trim();
}
export function yardstickRef(value: unknown, label: string): string {
  const result = yardstickText(value, label, 128);
  if (!isExploreEvidenceRef(result) || result.startsWith("file:") || result.split("/").includes("..")) {
    throw new EffectRuntimeRequestError(`${label} requires an opaque reference`);
  }
  return result;
}
/** The scope keys deliberately reuse Explore measurement comparison identity. */
export function normalizeWorkYardstickProfile(value: unknown): WorkYardstickProfile {
  const row = yardstickObject(value, ["metric", "unit", "higher_is_better", "comparison_scope", "input_revision", "evaluation_ref"], "yardstick profile");
  if (typeof row.higher_is_better !== "boolean") throw new EffectRuntimeRequestError("yardstick requires explicit metric direction");
  return {metric: yardstickText(row.metric, "metric", 80), unit: yardstickText(row.unit, "unit", 40),
    higher_is_better: row.higher_is_better, comparison_scope: yardstickRef(row.comparison_scope, "comparison_scope"),
    input_revision: yardstickText(row.input_revision, "input_revision", 160), evaluation_ref: yardstickRef(row.evaluation_ref, "evaluation_ref")};
}
type ProfileFields = Partial<Record<keyof WorkYardstickProfile, unknown>>;
export function matchesWorkYardstickProfile(row: ProfileFields, profile: ProfileFields): boolean {
  return typeof profile.higher_is_better === "boolean" && row.higher_is_better === profile.higher_is_better
    && (["metric", "unit", "comparison_scope", "input_revision", "evaluation_ref"] as const)
      .every(key => typeof profile[key] === "string" && profile[key] !== "" && row[key] === profile[key]);
}
