/** Restrict a routing proposal to one registered peer's advisory action lists.
 * The registry codec validates the resulting agent_profile_v1 in full. */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, requireNonEmptyString, type JsonObject} from "../runtime_decode.ts";

type RoutingField = "preferred_action_kinds" | "avoid_action_kinds";

export function projectAgentPreferencePatch(params: JsonObject): {profile: JsonObject; fields: RoutingField[]} {
  const patch = requireJsonObject(params.patch, "agent preferences");
  const agent = requireNonEmptyString(patch.agent_id, "agent_id");
  if (agent !== params.agent_id || params.registered !== true) {
    throw new EffectRuntimeRequestError("preferences require a registered peer");
  }
  const fields: RoutingField[] = [];
  const current = params.current === null ? null : requireJsonObject(params.current, "current profile");
  if (current && current.agent_id !== agent) {
    throw new EffectRuntimeRequestError("profile identity does not match registered peer");
  }
  const profile: JsonObject = current ? {...current} : {agent_id: agent};
  for (const field of Object.keys(patch)) {
    if (field === "agent_id") continue;
    if (field !== "preferred_action_kinds" && field !== "avoid_action_kinds") {
      throw new EffectRuntimeRequestError("only preferred_action_kinds and avoid_action_kinds are editable");
    }
    const patterns = patch[field];
    if (!Array.isArray(patterns) || !patterns.every(pattern => typeof pattern === "string")) {
      throw new EffectRuntimeRequestError(`${field} must be an array of action patterns`);
    }
    fields.push(field);
    if (patterns.length) profile[field] = patterns;
    else delete profile[field];
  }
  if (!fields.length) throw new EffectRuntimeRequestError("supply at least one action preference");
  if (!current && Object.keys(profile).length === 1) {
    throw new EffectRuntimeRequestError("cannot clear preferences on an absent profile");
  }
  return {profile, fields: fields.sort()};
}
