import {stripPythonWhitespace} from "../coordination/todo_agents.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean} from "../runtime_decode.ts";
import {pythonFieldText} from "./read_codec.ts";

type Preference = {rank: number; matched_field: string | null};
const neutral: Preference = Object.freeze({rank: 1, matched_field: null});
const ACTION_KIND_RE = /^[a-z][a-z0-9_-]{0,63}$/;
const ACTION_PATTERN_RE = /^[a-z0-9][a-z0-9_*-]{0,79}$/;
const ACTION_PATTERN_REGEX_CACHE = new Map<string, RegExp>();

export function isProfileAction(action: string): boolean {
  return ACTION_KIND_RE.test(action);
}

function matchActionPattern(pattern: string, action: string): boolean {
  if (!pattern.includes("*")) return pattern === action;
  let regex = ACTION_PATTERN_REGEX_CACHE.get(pattern);
  if (regex === undefined) {
    regex = new RegExp("^" + pattern.split("*").join(".*") + "$", "u");
    if (ACTION_PATTERN_REGEX_CACHE.size < 256) ACTION_PATTERN_REGEX_CACHE.set(pattern, regex);
  }
  return regex.test(action);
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
    if (typeof pattern !== "string" || !ACTION_PATTERN_RE.test(pattern)) {
      throw new EffectRuntimeRequestError("native quota profile requires normalized action patterns");
    }
    return matchActionPattern(pattern, action);
  });
  const explicit = stripPythonWhitespace(pythonFieldText(item, "task_class")).toLowerCase();
  return quotaProfilePreference({avoid: matches(profile.avoid_action_kinds), prefer: matches(profile.preferred_action_kinds),
    default_class: !!explicit && Array.isArray(profile.default_task_classes) && profile.default_task_classes.includes(explicit)});
}
