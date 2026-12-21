import {stripPythonWhitespace} from "../coordination/todo_agents.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean} from "../runtime_decode.ts";
import {pythonFieldText} from "./read_codec.ts";

type Preference = {rank: number; matched_field: string | null};
const neutral: Preference = Object.freeze({rank: 1, matched_field: null});

export function isProfileAction(action: string): boolean {
  return /^[a-z][a-z0-9_-]{0,63}$/.test(action);
}

/** One advisory ranking owner, used by native materialization and the legacy codec. */
export function quotaProfilePreference(facts: JsonObject): Preference {
  const avoid = requireBoolean(facts.avoid, "avoid"), prefer = requireBoolean(facts.prefer, "prefer");
  const defaultClass = requireBoolean(facts.default_class, "default_class");
  if (avoid) return {rank: 2, matched_field: "avoid_action_kinds"};
  if (prefer) return {rank: 0, matched_field: "preferred_action_kinds"};
  if (defaultClass) return {rank: 0, matched_field: "default_task_classes"};
  return neutral;
}

export function nativeProfilePreference(item: JsonObject, profile: JsonObject | null): Preference {
  if (profile === null) return neutral;
  const action = stripPythonWhitespace(pythonFieldText(item, "action_kind")).toLowerCase();
  const valid = isProfileAction(action);
  // Native profiles have already passed the registered profile grammar: only
  // literal action characters and '*' are allowed. Legacy fnmatch stays a codec.
  const matches = (value: unknown) => valid && Array.isArray(value) && value.some(pattern => {
    if (typeof pattern !== "string" || !/^[a-z0-9][a-z0-9_*-]{0,79}$/.test(pattern)) {
      throw new EffectRuntimeRequestError("native quota profile requires normalized action patterns");
    }
    return new RegExp("^" + pattern.split("*").join(".*") + "$", "u").test(action);
  });
  const explicit = stripPythonWhitespace(pythonFieldText(item, "task_class")).toLowerCase();
  return quotaProfilePreference({avoid: matches(profile.avoid_action_kinds), prefer: matches(profile.preferred_action_kinds),
    default_class: !!explicit && Array.isArray(profile.default_task_classes) && profile.default_task_classes.includes(explicit)});
}
