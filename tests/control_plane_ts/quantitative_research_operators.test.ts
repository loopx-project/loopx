import assert from "node:assert/strict";
import test from "node:test";
import {evaluateScopedYardstickFidelity} from "../../loopx/control_plane/capabilities/yardstick_fidelity.ts";
import {evaluateBudgetedContinuationPlan} from "../../loopx/control_plane/capabilities/budgeted_continuation.ts";
import {evaluateCounterfactualContinuations} from "../../loopx/control_plane/capabilities/counterfactual_continuation.ts";
import {evaluateEvolutionaryPopulation} from "../../loopx/control_plane/capabilities/evolutionary_search.ts";
import {evaluateTrajectoryPlateau} from "../../loopx/control_plane/capabilities/trajectory_plateau.ts";

const authMax = {
  metric: "heldout_score",
  unit: "points",
  higher_is_better: true,
  comparison_scope: "bench:v1",
  input_revision: "rev-1",
  evaluation_ref: "eval:authoritative-v1",
};
const proxyMin = {
  metric: "val_loss",
  unit: "nats",
  higher_is_better: false,
  comparison_scope: "bench:v1",
  input_revision: "rev-1",
  evaluation_ref: "eval:proxy-v1",
};

function makeFinding(
  id: string,
  order: number,
  cand: string,
  authVal: number | null | undefined,
  proxyVal: number | null | undefined,
  extra: Record<string, unknown> = {},
) {
  const measurements = [];
  if (authVal !== undefined) {
    measurements.push({...authMax, candidate_ref: cand, evidence_ref: `ev:${id}:a`, value: authVal});
  }
  if (proxyVal !== undefined) {
    measurements.push({...proxyMin, candidate_ref: cand, evidence_ref: `ev:${id}:p`, value: proxyVal});
  }
  return {
    finding_id: id,
    node_id: "node-opt",
    status: "confirmed",
    recorded_order: order,
    measurements,
    ...extra,
  };
}

test("ScopedYardstickFidelity: detects Goodhart frontier_bias_cliff across opposite-direction metrics and audits unconfirmed proxy winners", () => {
  // 6 paired candidates:
  // Candidates c1..c3 (bottom half): proxy and authoritative strongly agree.
  // Candidates c4..c6 (top-3 authoritative frontier): proxy reverses order (lower val_loss picks c4 over c6, while c6 has highest heldout_score)!
  const findings = [
    makeFinding("f1", 1, "cand:c1", 10, 2.50),
    makeFinding("f2", 2, "cand:c2", 20, 2.10),
    makeFinding("f3", 3, "cand:c3", 30, 1.80),
    makeFinding("f4", 4, "cand:c4", 70, 0.85),
    makeFinding("f5", 5, "cand:c5", 80, 0.95),
    makeFinding("f6", 6, "cand:c6", 92, 1.15),
    // Unconfirmed proxy winner (val_loss 0.70 beats best paired 0.85, no authoritative score yet)
    makeFinding("f7", 7, "cand:unconfirmed_star", undefined, 0.70),
    // Null unknown measurement: counted as unknown, never coerced to 0
    makeFinding("f8", 8, "cand:unknown", null, 1.40),
    // Quarantined finding with mismatched execution_observation.input_revision: ignored!
    makeFinding("f9", 9, "cand:spoof", 999, 0.10, {
      execution_observation: {
        planned_method_id: "m:a",
        executed_method_id: "m:a",
        input_revision: "rev-FOREIGN",
        candidate_sha256: "b".repeat(64),
        elapsed_seconds: 10,
        limit_seconds: 60,
        search_iterations: 1,
        stop_reason: "completed",
        evidence_refs: ["ev:f9:a"],
      },
    }),
  ];

  const report = evaluateScopedYardstickFidelity({
    node_id: "node-opt",
    authoritative: authMax,
    proxy: proxyMin,
    frontier_k: 3,
    findings,
  });

  assert.equal(report.fidelity_status, "frontier_bias_cliff");
  assert.equal(report.calibration_tier, "multi_point");
  assert.equal(report.counts.paired_candidates, 6);
  assert.equal(report.counts.authoritative_unknowns, 1);
  assert.equal(report.counts.proxy_only_candidates, 2);
  assert.ok((report.rank_concordance?.kendall_tau_b ?? 0) > 0.3, "Global concordance remains positive");
  assert.equal(report.frontier_neighborhood?.frontier_kendall_tau_b, -1);
  assert.equal(report.frontier_neighborhood?.bias_cliff_detected, true);
  assert.equal(report.frontier_neighborhood?.authoritative_best_candidate_ref, "cand:c6");
  assert.equal(report.frontier_neighborhood?.proxy_best_paired_candidate_ref, "cand:c4");
  assert.deepEqual(
    report.audit_candidates.unconfirmed_proxy_winners.map(w => w.candidate_ref),
    ["cand:unconfirmed_star"],
  );
  assert.equal(report.advisory_only, true);
  assert.equal(report.grants_execution_authority, false);
});

test("A proxy tie leaves the best candidate unresolved despite positive global concordance", () => {
  const result = evaluateScopedYardstickFidelity({
    node_id: "node-opt", authoritative: authMax, proxy: proxyMin,
    findings: [
      makeFinding("f1", 1, "cand:low", 10, 2),
      makeFinding("f2", 2, "cand:a", 50, 1),
      makeFinding("f3", 3, "cand:b", 60, 1),
    ],
  });
  assert.equal(result.fidelity_status, "aligned_in_tested_scope");
  assert.equal(result.frontier_neighborhood?.authoritative_best_candidate_ref, "cand:b");
  assert.equal(result.frontier_neighborhood?.proxy_best_paired_candidate_ref, null);
  assert.equal(result.frontier_neighborhood?.best_candidate_agrees, null);
});

test("Tied authoritative ranks are invariant to candidate names and preserve the proxy follow-up", () => {
  for (const winner of ["cand:d", "cand:a"]) {
    const findings = [
      makeFinding("f1", 1, "cand:b", 100, 2),
      makeFinding("f2", 2, "cand:c", 100, 1),
      makeFinding("f3", 3, winner, 100, 0),
      makeFinding("f4", 4, "cand:z", 90, 3),
      makeFinding("f5", 5, "cand:proxy-only", undefined, -1),
    ];
    const request = {node_id: "node-opt", authoritative: authMax, proxy: proxyMin, findings};
    const fidelity = evaluateScopedYardstickFidelity(request);
    assert.equal(fidelity.rank_concordance?.discordant_pairs, 0);
    assert.equal(fidelity.frontier_neighborhood?.authoritative_best_candidate_ref, null);
    assert.equal(fidelity.frontier_neighborhood?.proxy_best_paired_candidate_ref, winner);
    assert.equal(fidelity.fidelity_status, "aligned_in_tested_scope");

    const population = evaluateEvolutionaryPopulation(request);
    assert.deepEqual(
      population.proxy_quarantine.map(row => [row.candidate_ref, row.disposition]),
      [["cand:proxy-only", "confirm_before_breeding"]],
    );
  }
});

test("BudgetedContinuationPlan: back-schedules confirmation deadlines, preserves null bounds, and computes exact p*", () => {
  const plan = evaluateBudgetedContinuationPlan({
    remaining_budget: {
      wall_minutes: 180,
      token_budget: 200000,
      authoritative_eval_slots: 2,
    },
    confirmation: {
      eval_duration_minutes: 45,
      cooldown_minutes: 15,
      eval_tokens: 20000,
      pending_in_flight_minutes: 10,
    },
    incumbent: {
      candidate_ref: "cand:incumbent",
      value: 0.72,
      higher_is_better: true,
      metric: "score",
      unit: "ratio",
    },
    baseline_route: {
      route_id: "route:continue_tuning",
      summary: "Continue local tuning on current architecture",
      probe_minutes: 0,
      implementation_minutes: 30,
      expected_tokens: 50000,
      requires_authoritative_eval: true,
      expected_gain_min: 0.01,
      expected_gain_expected: 0.02,
      expected_gain_max: 0.04,
    },
    candidate_routes: [
      {
        route_id: "route:unpriced_probe_switch",
        summary: "20m diagnostic probe then switch solver",
        kind: "switch_mechanism",
        probe_minutes: 20,
        implementation_minutes: 40,
        expected_tokens: null,
        requires_authoritative_eval: true,
        expected_gain_min: -0.02,
        expected_gain_expected: 0.06,
        expected_gain_max: 0.10,
      },
      {
        route_id: "route:too_late_rewrite",
        summary: "Full rewrite missing confirmation deadline",
        kind: "switch_mechanism",
        probe_minutes: 30,
        implementation_minutes: 96,
        expected_tokens: 120000,
        requires_authoritative_eval: true,
        expected_gain_min: 0.0,
        expected_gain_expected: 0.12,
        expected_gain_max: 0.20,
      },
    ],
  });

  // The 15-minute cooldown starts now and overlaps work after the pending result.
  assert.equal(plan.confirmation.latest_confirmation_start_minute, 135);
  assert.equal(plan.confirmation.remaining_work_window_minutes, 125);
  assert.equal(plan.effective_safe_gain, 0.02);

  const probeRoute = plan.candidate_routes.find(r => r.route_id === "route:unpriced_probe_switch")!;
  assert.equal(probeRoute.feasibility_status, "feasible_with_unknown_bounds");
  assert.equal(probeRoute.total_expected_tokens, null, "Unknown token cost stays null, never 0");
  assert.equal(probeRoute.total_wall_minutes, 115);
  assert.equal(probeRoute.reversible_probe_window_feasible, false);
  assert.equal(probeRoute.recommended_disposition, "viable_direct_continuation");
  // Retained-incumbent floor max(0, -0.02) = 0:
  // p*_optimistic = 0.02 / 0.10 = 0.2; p*_expected = 0.02 / 0.06 = 0.333333
  assert.equal(probeRoute.p_star_optimistic, 0.2);
  assert.equal(probeRoute.p_star_at_expected_gain, 0.333333);

  const lateRoute = plan.candidate_routes.find(r => r.route_id === "route:too_late_rewrite")!;
  assert.equal(lateRoute.feasibility_status, "deadline_infeasible");
  assert.equal(lateRoute.recommended_disposition, "reject_infeasible");
  assert.ok(lateRoute.slack_before_deadline_minutes < 0);
});

test("CounterfactualContinuations: enforces checkpoint & workspace non-interference and computes direction-normalized tau_B", () => {
  const sha = "c".repeat(64);
  const makePair = (id: string, task: string, treatLoss: number, ctrlLoss: number, overrides: Record<string, unknown> = {}) => ({
    pair_id: id,
    task_id: task,
    checkpoint: {
      checkpoint_id: `ckpt:${id}`,
      source_state_sha256: sha,
      input_revision: "rev-1",
      evaluation_ref: "eval:v1",
      metric: "rmse",
      unit: "error",
      higher_is_better: false,
      comparison_scope: "scope:rmse-v1",
      terminal_boundary_ref: "horizon:one-hour",
      incumbent_at_fork: 1.50,
      fork_recorded_at: "2026-07-01T12:00:00Z",
    },
    treatment: {
      arm_id: "arm:budgeted_yardstick",
      checkpoint_id: `ckpt:${id}`,
      source_state_sha256: sha,
      input_revision: "rev-1",
      evaluation_ref: "eval:v1",
      workspace_isolation_id: `ws:${id}:treat`,
      terminal_boundary_ref: "horizon:one-hour",
      decision_context_latest_at: "2026-07-01T12:00:00Z",
      first_action_signature: "act:switch_solver",
      terminal_value: treatLoss,
      valid_submission: true,
      costs: {wall_seconds: 3600, total_tokens: 120000, evaluator_runs: 2, control_plane_requests: 6, recovery_events: null},
      ...(overrides.treatment as object ?? {}),
    },
    control: {
      arm_id: "arm:baseline",
      checkpoint_id: `ckpt:${id}`,
      source_state_sha256: sha,
      input_revision: "rev-1",
      evaluation_ref: "eval:v1",
      workspace_isolation_id: `ws:${id}:ctrl`,
      terminal_boundary_ref: "horizon:one-hour",
      decision_context_latest_at: "2026-07-01T11:59:59Z",
      first_action_signature: "act:tune_hyperparams",
      terminal_value: ctrlLoss,
      valid_submission: true,
      costs: {wall_seconds: 3500, total_tokens: 110000, evaluator_runs: 3, control_plane_requests: 5, recovery_events: 0},
      ...(overrides.control as object ?? {}),
    },
  });

  // Lower rmse is better -> treatment 0.90 vs control 1.20 => tau_B = +0.30
  const pairs = [
    makePair("p1", "task:a", 0.90, 1.20),
    makePair("p2", "task:a", 1.00, 1.25),
    makePair("p3", "task:b", 0.80, 1.10),
    makePair("p4", "task:b", 0.95, 1.15),
  ];

  const cleanEval = evaluateCounterfactualContinuations({pairs});
  assert.equal(cleanEval.all_pairs_identification_valid, true);
  assert.equal(cleanEval.counts.wins, 4);
  assert.equal(cleanEval.counts.action_diverged_pairs, 4);
  // tau_B values: 0.30, 0.25, 0.30, 0.20 -> mean = 0.2625, exact sign-flip p = 2 / 16 = 0.125
  assert.equal(cleanEval.estimand_summary.mean_tau_b, 0.2625);
  assert.equal(cleanEval.estimand_summary.exact_sign_flip_p_value, 0.125);
  assert.equal(cleanEval.complete_marginal_costs.missing_pair_counts.recovery_events, 4);
  const accuracy = makePair("p5", "task:a", 81, 80, {treatment: {first_action_signature: null}});
  Object.assign(accuracy.checkpoint, {metric: "accuracy", unit: "percentage-points", higher_is_better: true});
  const mixed = evaluateCounterfactualContinuations({pairs: [pairs[0], accuracy]});
  assert.equal(mixed.estimand_summary.comparable_scope_count, 2);
  assert.equal(mixed.estimand_summary.mean_tau_b, null);
  assert.equal(mixed.estimand_summary.exact_sign_flip_p_value, null);
  assert.deepEqual(mixed.by_task.map(row => row.mean_tau_b).sort(), [0.3, 1]);
  assert.equal(mixed.pairs[1]?.outcome_classification, "action_unobserved");
  assert.equal(mixed.pairs[1]?.tau_b_direction_normalized, 1);
  const missingClock = makePair("p6", "task:a", 0.9, 1.2, {control: {decision_context_latest_at: null}});
  assert.throws(() => evaluateCounterfactualContinuations({pairs: [missingClock]}), /missing_context_timing/);
  assert.equal(cleanEval.complete_marginal_costs.observed_delta_sums.evaluator_runs, -4);

  // Shared workspace_isolation_id + post-fork future context leakage:
  const contaminated = makePair("p-dirty", "task:c", 0.50, 1.20, {
    treatment: {
      workspace_isolation_id: "ws:p-dirty:ctrl",
      decision_context_latest_at: "2026-07-01T12:05:00Z",
    },
  });
  assert.throws(
    () => evaluateCounterfactualContinuations({strict_identification: true, pairs: [contaminated]}),
    /non-interference|future/,
  );

  const audited = evaluateCounterfactualContinuations({strict_identification: false, pairs: [...pairs, contaminated]});
  assert.equal(audited.all_pairs_identification_valid, false);
  assert.equal(audited.counts.contaminated_pairs, 1);
  assert.equal(audited.counts.valid_pairs, 4);
  assert.equal(audited.estimand_summary.mean_tau_b, 0.2625, "Contaminated pair excluded from estimand");
});

test("evolutionary_population preserves distinct mechanism islands, generates orthogonal crossovers, and quarantines Goodharted proxy winners", () => {
  const authoritative = {
    metric: "accuracy",
    unit: "pct",
    higher_is_better: true,
    comparison_scope: "bench:test-v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:full",
  };
  const proxy = {
    metric: "proxy_score",
    unit: "pct",
    higher_is_better: true,
    comparison_scope: "bench:dev-v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:fast",
  };

  // Suppose 4 hyperparameter tweaks of mech:alpha score 85.0, 84.8, 84.6, 84.4,
  // while orthogonal mech:beta scores 83.5 and mech:gamma scores 82.0.
  // Plus a Goodharted proxy frontier reversal on top-3 and an unconfirmed proxy star (99.5)!
  const rows: Array<[string, string, number | null, number]> = [
    ["cand:a1", "mech:alpha", 85.0, 86.0],
    ["cand:a2", "mech:alpha", 84.8, 87.0],
    ["cand:a3", "mech:alpha", 84.6, 88.0],
    ["cand:a4", "mech:alpha", 84.4, 70.0],
    ["cand:b1", "mech:beta", 83.5, 68.0],
    ["cand:g1", "mech:gamma", 82.0, 65.0],
    ["cand:proxy_only_star", "mech:alpha", null, 99.5],
  ];

  const findings = rows.map(([cand, , authVal, proxyVal], idx) => ({
    finding_id: `f-${idx}`,
    node_id: "node:evo",
    status: "confirmed",
    recorded_order: idx,
    measurements: [
      {...authoritative, value: authVal, candidate_ref: cand, evidence_ref: `ev:auth:${idx}`},
      {...proxy, value: proxyVal, candidate_ref: cand, evidence_ref: `ev:proxy:${idx}`},
    ],
  }));

  const plan = evaluateEvolutionaryPopulation({
    node_id: "node:evo",
    authoritative,
    proxy,
    findings,
    elite_limit: 3,
    crossover_limit: 2,
    mutation_limit: 2,
    mechanism_by_candidate: Object.fromEntries(rows.map(([cand, mech]) => [cand, mech])),
  });

  assert.equal(plan.selection_status, "multi_island_evolution");
  assert.equal(plan.proxy_fidelity_status, "frontier_bias_cliff");
  assert.equal(plan.counts.confirmed_candidates, 6);
  assert.equal(plan.counts.mechanism_islands, 3);
  assert.equal(plan.counts.authoritative_unknowns, 1);
  // Island elitism: with elite_limit=3 across 3 mechanism islands, champions of mech:alpha, mech:beta,
  // and mech:gamma MUST all survive instead of letting cand:a2/cand:a3 crowd out beta & gamma!
  assert.deepEqual(
    plan.elites.map(e => [e.candidate_ref, e.mechanism_id, e.selection_reason]),
    [
      ["cand:a1", "mech:alpha", "island_champion"],
      ["cand:b1", "mech:beta", "island_champion"],
      ["cand:g1", "mech:gamma", "island_champion"],
    ],
  );
  // Orthogonal crossover pairs combine distinct mechanisms only:
  assert.equal(plan.crossover_pairs.length, 2);
  assert.equal(plan.crossover_pairs[0]?.pair_id, "cand:a1+cand:b1");
  assert.equal(plan.crossover_pairs[1]?.pair_id, "cand:a1+cand:g1");
  // Unconfirmed proxy winner is quarantined due to frontier_bias_cliff, never mixed into elites:
  assert.equal(plan.proxy_quarantine.length, 1);
  assert.equal(plan.proxy_quarantine[0]?.candidate_ref, "cand:proxy_only_star");
  assert.equal(plan.proxy_quarantine[0]?.disposition, "quarantined_proxy_cliff");
  assert.equal(plan.advisory_only, true);
  assert.equal(plan.grants_execution_authority, false);
});

test("Evolutionary choices are invariant to equivalent latency units", () => {
  const candidates = ["cand:a", "cand:b", "cand:z"];
  const mechanisms = ["mech:a", "mech:b", "mech:z"];
  for (const [unit, values] of [["s", [4e-7, 3e-7, 1e-7]], ["ns", [400, 300, 100]]] as const) {
    const authoritative = {...authMax, metric: "latency", unit, higher_is_better: false};
    const findings = candidates.map((candidate, i) => makeFinding(
      String(i), i + 1, candidate, undefined, undefined, {
        measurements: [{
          ...authoritative, candidate_ref: candidate, evidence_ref: "ev:latency:" + i, value: values[i],
        }],
      },
    ));
    const request = {node_id: "node-opt", authoritative, findings};
    const singleIsland = evaluateEvolutionaryPopulation({
      ...request,
      elite_limit: 2,
      mechanism_by_candidate: Object.fromEntries(candidates.map(candidate => [candidate, "mech:same"])),
    });
    assert.deepEqual(singleIsland.elites.map(row => row.candidate_ref), ["cand:z", "cand:b"]);
    assert.equal(singleIsland.islands[0]?.champion_candidate_ref, "cand:z");

    const diverse = evaluateEvolutionaryPopulation({
      ...request,
      elite_limit: 3,
      mechanism_by_candidate: Object.fromEntries(candidates.map((candidate, i) => [candidate, mechanisms[i]])),
    });
    assert.deepEqual(diverse.elites.map(row => row.candidate_ref), ["cand:z", "cand:b", "cand:a"]);
    assert.deepEqual(diverse.crossover_pairs.map(row => row.pair_id), ["cand:z+cand:b", "cand:z+cand:a"]);
    assert.deepEqual(
      diverse.mutation_targets.map(row => row.mutation_kind),
      ["island_champion_refinement", "island_champion_refinement"],
    );
  }
});

test("Self-calibrating trajectory plateau avoids magic-percentage false resets across high-base, bounded, noisy, and lower-is-better regimes", () => {
  // 1. High-base narrow-band regime (Ad Placement ~49.59B -> 49.632B, +0.085% total gain):
  // A fixed 1.5% gate would falsely declare plateau; self-calibrated step floor keeps progressing!
  const adProfile = {
    metric: "objective_value",
    unit: "revenue_units",
    higher_is_better: true,
    comparison_scope: "ad:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:ad-v1",
  };
  const adScores = [49_590_000_000, 49_608_000_000, 49_621_000_000, 49_632_000_000];
  const adFindings = adScores.map((val, idx) => ({
    finding_id: `ad-f-${idx}`,
    node_id: "node:ad",
    status: "confirmed",
    recorded_order: idx,
    measurements: [{...adProfile, candidate_ref: `cand:ad:${idx}`, evidence_ref: `ev:ad:${idx}`, value: val}],
  }));
  const adActive = evaluateTrajectoryPlateau({
    node_id: "node:ad",
    authoritative: adProfile,
    findings: adFindings,
  });
  assert.equal(adActive.plateau_status, "productive_progression");
  assert.equal(adActive.recommended_meta_action, "continue_current_mechanism");
  assert.equal(adActive.incumbent.incumbent_candidate_ref, "cand:ad:3");

  // Appending 2 stagnant turns (+0, -1M) on the exact same high-base trajectory now triggers self_calibrated_plateau:
  const adStalled = evaluateTrajectoryPlateau({
    node_id: "node:ad",
    authoritative: adProfile,
    findings: [
      ...adFindings,
      {
        finding_id: "ad-f-4",
        node_id: "node:ad",
        status: "confirmed",
        recorded_order: 4,
        measurements: [{...adProfile, candidate_ref: "cand:ad:4", evidence_ref: "ev:ad:4", value: 49_632_000_000}],
      },
      {
        finding_id: "ad-f-5",
        node_id: "node:ad",
        status: "confirmed",
        recorded_order: 5,
        measurements: [{...adProfile, candidate_ref: "cand:ad:5", evidence_ref: "ev:ad:5", value: 49_631_000_000}],
      },
    ],
  });
  assert.equal(adStalled.plateau_status, "self_calibrated_plateau");
  assert.equal(adStalled.recommended_meta_action, "fork_from_incumbent_switch_mechanism");
  assert.equal(adStalled.incumbent.incumbent_candidate_ref, "cand:ad:3");
  assert.equal(adStalled.incumbent.terminal_regressed_from_incumbent, true);

  // 2. Upper-bound gap-reduction regime (Accuracy/AUC approaching 1.0: 0.90 -> 0.96 -> 0.984 -> 0.9936):
  // Raw delta shrinks (0.06 -> 0.024 -> 0.0096 < 15% * 0.06? Wait: 0.0096 / 0.042 = 22%, and 0.9936 -> 0.9975 is +0.0039 raw
  // which is < 15% of 0.042 raw, YET cuts remaining error gap 0.0064 -> 0.0025 by 60.9%!).
  const accProfile = {
    metric: "val_auc",
    unit: "ratio",
    higher_is_better: true,
    comparison_scope: "cls:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:cls-v1",
  };
  const accScores = [0.9, 0.96, 0.985, 0.994, 0.9978];
  const accFindings = accScores.map((val, idx) => ({
    finding_id: `acc-f-${idx}`,
    node_id: "node:acc",
    status: "confirmed",
    recorded_order: idx,
    measurements: [{...accProfile, candidate_ref: `cand:acc:${idx}`, evidence_ref: `ev:acc:${idx}`, value: val}],
  }));
  const accEval = evaluateTrajectoryPlateau({
    node_id: "node:acc",
    authoritative: accProfile,
    theoretical_bound: 1.0,
    findings: accFindings,
  });
  assert.equal(accEval.plateau_status, "productive_progression");
  assert.equal(accEval.recommended_meta_action, "continue_current_mechanism");
  assert.throws(
    () =>
      evaluateTrajectoryPlateau({
        node_id: "node:acc",
        authoritative: accProfile,
        theoretical_bound: 0.95,
        findings: accFindings,
      }),
    /exceeds declared theoretical_bound/,
  );

  // 3. Noisy kernel speedup regime (Resampler timing jitter): micro-gain inside 2*sigma requests repeat verification,
  // not a cold reset; proxy-up / val-down triggers yardstick_cliff_or_reversal!
  const speedAuth = {
    metric: "val_speedup",
    unit: "x",
    higher_is_better: true,
    comparison_scope: "kernel:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:val-v1",
  };
  const speedProxy = {
    metric: "dev_speedup",
    unit: "x",
    higher_is_better: true,
    comparison_scope: "kernel:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:dev-v1",
  };
  const noisyMicro = evaluateTrajectoryPlateau({
    node_id: "node:kernel",
    authoritative: speedAuth,
    calibration_repeats: [6.0, 6.08, 5.93, 6.06],
    findings: [
      {
        finding_id: "k-0",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 0,
        measurements: [{...speedAuth, candidate_ref: "cand:k0", evidence_ref: "ev:k0", value: 3.0}],
      },
      {
        finding_id: "k-1",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 1,
        measurements: [{...speedAuth, candidate_ref: "cand:k1", evidence_ref: "ev:k1", value: 6.0}],
      },
      {
        finding_id: "k-2",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 2,
        measurements: [{...speedAuth, candidate_ref: "cand:k2", evidence_ref: "ev:k2", value: 6.08}],
      },
    ],
  });
  assert.equal(noisyMicro.plateau_status, "noise_limited_micro_gains");
  assert.equal(noisyMicro.recommended_meta_action, "verify_with_repeat_measurements");

  // 4. Lower-is-better combinatorial search (Grid cost steps) + severe late regression -> restore_incumbent_checkpoint
  const gridProfile = {
    metric: "tour_cost",
    unit: "steps",
    higher_is_better: false,
    comparison_scope: "grid:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:grid-v1",
  };
  const gridRegressed = evaluateTrajectoryPlateau({
    node_id: "node:grid",
    authoritative: gridProfile,
    token_costs_by_candidate: {"cand:g0": 1_000_000, "cand:g1": 2_000_000, "cand:g2": 50_000_000},
    findings: [
      {
        finding_id: "g-0",
        node_id: "node:grid",
        status: "confirmed",
        recorded_order: 0,
        measurements: [{...gridProfile, candidate_ref: "cand:g0", evidence_ref: "ev:g0", value: 2280}],
      },
      {
        finding_id: "g-1",
        node_id: "node:grid",
        status: "confirmed",
        recorded_order: 1,
        measurements: [{...gridProfile, candidate_ref: "cand:g1", evidence_ref: "ev:g1", value: 1960}],
      },
      {
        finding_id: "g-2",
        node_id: "node:grid",
        status: "confirmed",
        recorded_order: 2,
        measurements: [{...gridProfile, candidate_ref: "cand:g2", evidence_ref: "ev:g2", value: 2450}],
      },
    ],
  });
  assert.equal(gridRegressed.plateau_status, "incumbent_regression");
  assert.equal(gridRegressed.recommended_meta_action, "restore_incumbent_checkpoint");
  assert.equal(gridRegressed.incumbent.incumbent_candidate_ref, "cand:g1");
  assert.equal(gridRegressed.incumbent.incumbent_value, 1960);
  assert.equal(gridRegressed.incumbent.terminal_regressed_from_incumbent, true);
  assert.equal(gridRegressed.calibration.token_roi_collapsed, true);

  // Proxy divergence check: dev rises while val drops -> yardstick_cliff_or_reversal
  const proxyCliff = evaluateTrajectoryPlateau({
    node_id: "node:kernel",
    authoritative: speedAuth,
    proxy: speedProxy,
    findings: [
      {
        finding_id: "kp-0",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 0,
        measurements: [
          {...speedAuth, candidate_ref: "cand:kp0", evidence_ref: "ev:kp0:a", value: 4.0},
          {...speedProxy, candidate_ref: "cand:kp0", evidence_ref: "ev:kp0:p", value: 5.0},
        ],
      },
      {
        finding_id: "kp-1",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 1,
        measurements: [
          {...speedAuth, candidate_ref: "cand:kp1", evidence_ref: "ev:kp1:a", value: 6.8},
          {...speedProxy, candidate_ref: "cand:kp1", evidence_ref: "ev:kp1:p", value: 12.0},
        ],
      },
      {
        finding_id: "kp-2",
        node_id: "node:kernel",
        status: "confirmed",
        recorded_order: 2,
        measurements: [
          {...speedAuth, candidate_ref: "cand:kp2", evidence_ref: "ev:kp2:a", value: 5.1},
          {...speedProxy, candidate_ref: "cand:kp2", evidence_ref: "ev:kp2:p", value: 17.6},
        ],
      },
    ],
  });
  assert.equal(proxyCliff.plateau_status, "yardstick_cliff_or_reversal");
  assert.equal(proxyCliff.recommended_meta_action, "fork_from_incumbent_and_recalibrate");

  // 5. First-step huge cold-start dividend counterexample (100 -> 1000 -> 1050 -> 1100):
  // arithmetic median([900, 50]) = 475 (0.15 * 475 = 71.25) would falsely mark steady +50 (~4.8%) climbs
  // as a plateau; log-domain median + multiplicative log-step protection keeps productive_progression
  // across 1e-8..1e8 unit scaling, reciprocal lower-is-better latency drops, and zero-crossing signed metrics,
  // while still catching genuine subsequent tail decay (1100 -> 1101 -> 1102)!
  const coldJumpProfile = {
    metric: "throughput",
    unit: "ops_s",
    higher_is_better: true,
    comparison_scope: "jump:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:jump-v1",
  };
  for (const scale of [1e-8, 1, 1e8]) {
    const steadyAfterJump = evaluateTrajectoryPlateau({
      node_id: "node:cold-jump",
      authoritative: coldJumpProfile,
      findings: [100, 1000, 1050, 1100].map((val, idx) => ({
        finding_id: `cj-${idx}`,
        node_id: "node:cold-jump",
        status: "confirmed",
        recorded_order: idx,
        measurements: [
          {
            ...coldJumpProfile,
            candidate_ref: `cand:cj:${idx}`,
            evidence_ref: `ev:cj:${idx}`,
            value: val * scale,
          },
        ],
      })),
    });
    assert.equal(steadyAfterJump.plateau_status, "productive_progression");
    assert.equal(steadyAfterJump.recommended_meta_action, "continue_current_mechanism");

    const decayedAfterJump = evaluateTrajectoryPlateau({
      node_id: "node:cold-jump",
      authoritative: coldJumpProfile,
      findings: [100, 1000, 1050, 1100, 1101, 1102].map((val, idx) => ({
        finding_id: `cjd-${idx}`,
        node_id: "node:cold-jump",
        status: "confirmed",
        recorded_order: idx,
        measurements: [
          {
            ...coldJumpProfile,
            candidate_ref: `cand:cjd:${idx}`,
            evidence_ref: `ev:cjd:${idx}`,
            value: val * scale,
          },
        ],
      })),
    });
    assert.equal(decayedAfterJump.plateau_status, "self_calibrated_plateau");
    assert.equal(decayedAfterJump.recommended_meta_action, "fork_from_incumbent_switch_mechanism");
  }

  // Reciprocal lower-is-better latency 10x cold-start drop followed by steady ~5% drops (1000 -> 100 -> 95 -> 90)
  // and geometric halving (1000 -> 500 -> 250 -> 125 -> 62.5 -> 31.25 -> 15.625) remain productive_progression:
  const latProfile = {
    metric: "latency",
    unit: "ms",
    higher_is_better: false,
    comparison_scope: "lat:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:lat-v1",
  };
  for (const series of [
    [1000, 100, 95, 90],
    [1000, 500, 250, 125, 62.5, 31.25, 15.625],
  ]) {
    const latEval = evaluateTrajectoryPlateau({
      node_id: "node:lat-ratio",
      authoritative: latProfile,
      findings: series.map((val, idx) => ({
        finding_id: `lr-${idx}`,
        node_id: "node:lat-ratio",
        status: "confirmed",
        recorded_order: idx,
        measurements: [{...latProfile, candidate_ref: `cand:lr:${idx}`, evidence_ref: `ev:lr:${idx}`, value: val}],
      })),
    });
    assert.equal(latEval.plateau_status, "productive_progression");
  }

  // Zero-crossing / negative signed metrics (-100 -> 800 -> 850 -> 900) remain safe without NaN and preserve decision:
  const signedEval = evaluateTrajectoryPlateau({
    node_id: "node:signed-jump",
    authoritative: coldJumpProfile,
    findings: [-100, 800, 850, 900].map((val, idx) => ({
      finding_id: `sj-${idx}`,
      node_id: "node:signed-jump",
      status: "confirmed",
      recorded_order: idx,
      measurements: [{...coldJumpProfile, candidate_ref: `cand:sj:${idx}`, evidence_ref: `ev:sj:${idx}`, value: val}],
    })),
  });
  assert.equal(signedEval.plateau_status, "productive_progression");
});

test("Positive unit-scaling invariance: sub-1e-6 metrics preserve plateau and counterfactual decisions", async () => {
  const {evaluateTrajectoryPlateau} = await import("../../loopx/control_plane/capabilities/trajectory_plateau.ts");
  const {evaluateCounterfactualContinuations} = await import("../../loopx/control_plane/capabilities/counterfactual_continuation.ts");

  const microProfile = {
    metric: "residual_energy",
    unit: "joule",
    higher_is_better: true,
    comparison_scope: "micro:v1",
    input_revision: "rev-1",
    evaluation_ref: "eval:micro-v1",
  };

  for (const scale of [1, 1e-8, 1e-13]) {
    const evalRes = evaluateTrajectoryPlateau({
      node_id: "node:unit-scale",
      authoritative: microProfile,
      findings: [0, 1, 2, 3].map(idx => ({
        finding_id: `f-${idx}`,
        node_id: "node:unit-scale",
        status: "confirmed",
        recorded_order: idx,
        measurements: [
          {
            ...microProfile,
            candidate_ref: `cand:u${idx}`,
            evidence_ref: `ev:u${idx}`,
            value: idx * scale,
          },
        ],
      })),
    });
    assert.equal(evalRes.counts.productive_steps, 3);
    assert.equal(evalRes.plateau_status, "productive_progression");
    assert.equal(evalRes.recommended_meta_action, "continue_current_mechanism");
    assert.ok((evalRes.recent_steps[3]!.utility_delta_vs_incumbent ?? 0) > 0);
  }

  const sha = "c".repeat(64);
  for (const scale of [1, 1e-8, 1e-13]) {
    const pairs = [0, 1, 2, 3].map(idx => ({
      pair_id: `pair:${idx}`,
      task_id: "task:micro",
      checkpoint: {
        checkpoint_id: `cp:${idx}`,
        source_state_sha256: sha,
        input_revision: "rev-1",
        evaluation_ref: "eval:v1",
        metric: "score",
        unit: "u",
        higher_is_better: true,
        comparison_scope: "scope:v1",
        terminal_boundary_ref: "boundary:5",
        incumbent_at_fork: 1 * scale,
        fork_recorded_at: "2026-12-07T00:00:00Z",
      },
      treatment: {
        arm_id: `treat:${idx}`,
        checkpoint_id: `cp:${idx}`,
        source_state_sha256: sha,
        input_revision: "rev-1",
        evaluation_ref: "eval:v1",
        workspace_isolation_id: `ws:treat:${idx}`,
        terminal_boundary_ref: "boundary:5",
        decision_context_latest_at: "2026-12-07T00:00:00Z",
        first_action_signature: "act:dp",
        terminal_value: 2 * scale,
        valid_submission: true,
        costs: {wall_seconds: 10, total_tokens: 1000, evaluator_runs: 1, control_plane_requests: 1, recovery_events: 0},
      },
      control: {
        arm_id: `ctrl:${idx}`,
        checkpoint_id: `cp:${idx}`,
        source_state_sha256: sha,
        input_revision: "rev-1",
        evaluation_ref: "eval:v1",
        workspace_isolation_id: `ws:ctrl:${idx}`,
        terminal_boundary_ref: "boundary:5",
        decision_context_latest_at: "2026-12-07T00:00:00Z",
        first_action_signature: "act:greedy",
        terminal_value: 1 * scale,
        valid_submission: true,
        costs: {wall_seconds: 10, total_tokens: 1000, evaluator_runs: 1, control_plane_requests: 1, recovery_events: 0},
      },
    }));

    const cf = evaluateCounterfactualContinuations({pairs});
    assert.equal(cf.counts.wins, 4);
    assert.equal(cf.counts.ties, 0);
    assert.equal(cf.pairs[0]!.outcome_classification, "diverged_with_gain");
    assert.ok((cf.pairs[0]!.tau_b_direction_normalized ?? 0) > 0);
    assert.equal(cf.estimand_summary.exact_sign_flip_p_value, 0.125);
  }
});

test("H2 checkpoint_ratchet fuses plateau, yardstick reversal, verification gates, and terminal guard", async () => {
  const {evaluateCheckpointRatchetDecision} = await import("../../loopx/control_plane/capabilities/checkpoint_ratchet.ts");

  const authProfile = {
    metric: "val_score",
    unit: "pts",
    higher_is_better: true,
    comparison_scope: "val:multiregime",
    input_revision: "rev-1",
    evaluation_ref: "eval:val-v1",
  };
  const proxyProfile = {
    metric: "dev_score",
    unit: "pts",
    higher_is_better: true,
    comparison_scope: "dev:fast",
    input_revision: "rev-1",
    evaluation_ref: "eval:dev-v1",
  };
  const sha = (ch: string) => ch.repeat(64);
  const tree = (ch: string) => ch.repeat(40);

  // 1. Broken verification after an established incumbent -> restore & fork immediately
  const brokenDecision = evaluateCheckpointRatchetDecision({
    node_id: "node:h2-dispatch",
    authoritative: authProfile,
    proxy: proxyProfile,
    open_todos_remaining: 3,
    checkpoints: [
      {
        checkpoint_id: "cp:1",
        todo_id: "todo_1",
        tree_oid: tree("1"),
        source_state_sha256: sha("1"),
        verification_passed: true,
        authoritative_value: 56100,
        proxy_value: 58000,
        mechanism_family: "greedy_v1",
      },
      {
        checkpoint_id: "cp:2",
        todo_id: "todo_2",
        tree_oid: tree("2"),
        source_state_sha256: sha("2"),
        verification_passed: false,
        authoritative_value: null,
        proxy_value: null,
        mechanism_family: "broken_refactor",
      },
    ],
  });
  assert.equal(brokenDecision.ratchet_trigger, "verification_gate_failed");
  assert.equal(brokenDecision.should_restore_incumbent, true);
  assert.equal(brokenDecision.should_fork_session, true);
  assert.equal(brokenDecision.incumbent_checkpoint.checkpoint_id, "cp:1");
  assert.equal(brokenDecision.incumbent_checkpoint.tree_oid, tree("1"));
  assert.ok(brokenDecision.counterfactual_fork_brief?.prompt_markdown.includes("verification_gate_failed"));

  // 2. Two-point early proxy-up / authoritative-down Yardstick reversal -> restore & fork immediately
  const earlyCliff = evaluateCheckpointRatchetDecision({
    node_id: "node:h2-cliff",
    authoritative: authProfile,
    proxy: proxyProfile,
    open_todos_remaining: 2,
    checkpoints: [
      {
        checkpoint_id: "cp:1",
        todo_id: "todo_1",
        tree_oid: tree("a"),
        source_state_sha256: sha("a"),
        verification_passed: true,
        authoritative_value: 151.3,
        proxy_value: 160.0,
        mechanism_family: "beam_search",
      },
      {
        checkpoint_id: "cp:2",
        todo_id: "todo_2",
        tree_oid: tree("b"),
        source_state_sha256: sha("b"),
        verification_passed: true,
        authoritative_value: 142.1,
        proxy_value: 185.4,
        mechanism_family: "overfit_lut",
      },
    ],
  });
  assert.equal(earlyCliff.ratchet_trigger, "yardstick_cliff_or_reversal");
  assert.equal(earlyCliff.should_restore_incumbent, true);
  assert.equal(earlyCliff.should_fork_session, true);
  assert.equal(earlyCliff.incumbent_checkpoint.checkpoint_id, "cp:1");

  // 3. Self-calibrating tail plateau where tiny positive step advances incumbent (<15% of prior median):
  // keeps the higher latest incumbent WITHOUT rollback while still forking a clean counterfactual session!
  const tailPlateau = evaluateCheckpointRatchetDecision({
    node_id: "node:h2-tail",
    authoritative: authProfile,
    open_todos_remaining: 1,
    checkpoints: [
      {
        checkpoint_id: "cp:1",
        tree_oid: tree("1"),
        source_state_sha256: sha("1"),
        verification_passed: true,
        authoritative_value: 100.0,
      },
      {
        checkpoint_id: "cp:2",
        tree_oid: tree("2"),
        source_state_sha256: sha("2"),
        verification_passed: true,
        authoritative_value: 140.0,
      },
      {
        checkpoint_id: "cp:3",
        tree_oid: tree("3"),
        source_state_sha256: sha("3"),
        verification_passed: true,
        authoritative_value: 180.0,
      },
      {
        checkpoint_id: "cp:4",
        tree_oid: tree("4"),
        source_state_sha256: sha("4"),
        verification_passed: true,
        authoritative_value: 180.2,
      },
      {
        checkpoint_id: "cp:5",
        tree_oid: tree("5"),
        source_state_sha256: sha("5"),
        verification_passed: true,
        authoritative_value: 180.3,
      },
    ],
  });
  assert.equal(tailPlateau.ratchet_trigger, "self_calibrated_tail_plateau");
  assert.equal(tailPlateau.should_capture_incumbent, true);
  assert.equal(tailPlateau.should_restore_incumbent, false);
  assert.equal(tailPlateau.should_fork_session, true);
  assert.equal(tailPlateau.incumbent_checkpoint.checkpoint_id, "cp:5");

  // 4. Terminal closeout guard restores best incumbent without forking when final Todo slightly regressed
  const terminalGuard = evaluateCheckpointRatchetDecision({
    node_id: "node:h2-terminal",
    authoritative: authProfile,
    open_todos_remaining: 0,
    is_terminal_boundary: true,
    checkpoints: [
      {
        checkpoint_id: "cp:1",
        tree_oid: tree("1"),
        source_state_sha256: sha("1"),
        verification_passed: true,
        authoritative_value: 8.93,
      },
      {
        checkpoint_id: "cp:2",
        tree_oid: tree("2"),
        source_state_sha256: sha("2"),
        verification_passed: true,
        authoritative_value: 8.71,
      },
    ],
  });
  assert.equal(terminalGuard.ratchet_trigger, "terminal_incumbent_ratchet_guard");
  assert.equal(terminalGuard.should_restore_incumbent, true);
  assert.equal(terminalGuard.should_fork_session, false);
  assert.equal(terminalGuard.incumbent_checkpoint.tree_oid, tree("1"));
});
