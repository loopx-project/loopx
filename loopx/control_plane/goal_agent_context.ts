/** Composition root only: each capability owns its advisory lifecycle rules. */
import { projectAgentContext } from "./agent_context.ts";
import { BUILTIN_DOMAIN_CAPABILITY_REGISTRY } from "./domain_pack/builtin_capabilities.ts";
import type { JsonObject } from "./effect_program.ts";
import { jsonObject, requireJsonObject } from "./runtime_decode.ts";
import { subagentContextConfiguration, subagentContextProvider } from "./subagent_context.ts";

export function evaluateGoalAgentContext(value: unknown): JsonObject | null {
  const input = requireJsonObject(value, "Goal agent context");
  const policy = jsonObject(input.capability_improvement);
  const observations: JsonObject = { ...(jsonObject(input.observations) ?? {}) };
  if (input.delegation_facts != null) observations.delegation_facts = input.delegation_facts;
  return projectAgentContext(
    {
      phase: input.phase,
      scope: input.scope,
      observations,
      capabilities: {
        multi_subagent: subagentContextConfiguration(input.orchestration),
        goal_capability_organization: { enabled: policy?.mode === "bounded", policy },
      },
    },
    [subagentContextProvider, ...BUILTIN_DOMAIN_CAPABILITY_REGISTRY.contextProviders()],
  );
}
