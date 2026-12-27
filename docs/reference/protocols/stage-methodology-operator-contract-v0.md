# Stage Methodology Operator Contract v0

Status: supported TypeScript control-plane contract for composable long-horizon
decision methodologies and advisory quantitative planning operators.

As LoopX grows beyond pairwise work comparisons into multi-point proxy
calibration, 18h+ confirmation-budgeted continuation, same-checkpoint
counterfactual attribution, and evolutionary population search, implementing
each methodology as bespoke stage glue across `admission`, `compile_context`,
`execute_verify`, `writeback_settle`, and `feedback_evolve` repeatedly produces
five recurring failure classes:

1. **Feature-off and quiet-turn leakage**: truthy flag coercion or untriggered
   cues inflate prompt entry cost and control-plane overhead.
2. **Frozen-prefix and late-replay drift**: mixing append order with wall-clock
   timestamps, tied commit clocks, or post-prefix repeated citations mutates
   historical receipts on retry or replay.
3. **Unbounded compact projections**: variable-length findings or measurement
   tables leak into hot-path turn context or Effect RPC payloads without
   explicit item caps, omitted counts, or a cold-path `details_command`.
4. **Cross-scope contamination and silent zero coercion**: comparing across
   different `node_id`, `comparison_scope`, `input_revision`, `evaluation_ref`,
   `todo_id`, or `target` bindings—or coercing unknown `null` measurements and
   resource bounds to `0`—corrupts quantitative direction choices.
5. **Advisory-to-authority escalation**: advisory planning cues accidentally
   emit admission, lease, gate-override, or execution-authorization fields.

`stage_methodology_operator_catalog_v0` (`loopx/control_plane/capabilities/stage_methodology_operator.ts`)
establishes one browser-safe TypeScript kernel for all methodology operators.
existing control-plane mechanisms (`work_yardstick` in `yardstick_decision.ts` /
`yardstick_source.ts` and `stride_review` in `stride_policy.ts`) and quantitative
research operators (`yardstick_fidelity.ts`, `budgeted_continuation.ts`,
`counterfactual_continuation.ts`, `evolutionary_search.ts`,
`trajectory_plateau.ts`, and `checkpoint_ratchet.ts`) share the same
activation, replay-window, scope-tuple, digest, bounded-projection, and
non-escalation primitives. Python CLI/API surfaces act strictly as transport and
canonical state loaders; dashboard readers reuse the same output verifier.

## Five Canonical Control Stages (`LOOPX_CONTROL_STAGES`)

| Stage ID | Lifecycle Responsibility | Methodology Operator Contract |
| --- | --- | --- |
| `admission` | `quota should-run`, trigger matching, lease/claim eligibility, stop/wait boundaries | Strict boolean opt-in (`evaluateMethodologyActivation`); zero silent spend or claim creation |
| `compile_context` | `turn-context`, progressive hot-path cues, cold-path `details_command` | Bounded advisory cues (`projectBoundedMethodologyItems`) over frozen canonical prefixes |
| `execute_verify` | Agent work execution, candidate probes, evaluator runs, isolated branches | Exact scope-tuple matching (`matchesExactScopeTuple`) and checkpoint/workspace isolation |
| `writeback_settle` | `explore finding`, `refresh-state`, replay-deterministic delivery receipts | Canonical append-prefix & committed-clock windowing (`selectCanonicalEvidenceWindow`, `isHistoricalReplayPrecedingCurrent`) |
| `feedback_evolve` | Proxy fidelity, confirmation back-scheduling, counterfactual attribution, evolutionary selection | Read-only typed schemas verified at runtime by `assertMethodologyOperatorOutput` |

## Shared Anti-Entropy Primitives

1. **Strict Feature-Off & Quiet-Turn Isolation (`evaluateMethodologyActivation`)**:
   Requires `enabled === true` (never truthy `"true"` or `1`). Suppresses cues
   when `quiet_turn_policy === "silent_when_untriggered"` and `trigger_active === false`,
   when `quiet_turn_policy === "due_obligation_only"` and
   (`due_obligation_active === false` or `trigger_active === false`),
   or when any `required_scope` key is blank.
2. **Canonical Prefix & Replay-Precedence Guards (`normalizeCanonicalSourceSnapshot`, `selectCanonicalEvidenceWindow`, `isHistoricalReplayPrecedingCurrent`)**:
   Validates lowercase 64-hex SHA-256 digests (`isValidContentSha256`) through
   the single `content_digest.ts` owner. Uncited work observations enter a
   post-decision window only when both `recorded_order >= workObservationStart`
   and committed timestamp strictly exceeds the decision timestamp
   (`committed > decisionTimeMicros`). Tied or missing clocks never promote a
   delayed replay into new evidence.
3. **Exact Scope-Tuple & Work-Identity Isolation (`matchesExactScopeTuple`, `matchesWorkIdentity`)**:
   Compares exact values across every declared scope key (`metric`, `unit`,
   `higher_is_better`, `comparison_scope`, `input_revision`, `evaluation_ref`)
   and work binding (`goal_id`, `agent_id`, `todo_id`). Unknown measurements and
   resource bounds remain `null`.
4. **Bounded Hot-Path Projections (`projectBoundedMethodologyItems`)**:
   Slices hot-path arrays to `maxItems`, returning exact `omitted_count` and an
   optional `details_command`.
5. **Runtime Non-Escalation Output Verifier (`verifyMethodologyOperatorOutput`, `assertMethodologyOperatorOutput`)**:
   Separates `operator_role` across `advisory_cue` (`advisory_only: true`,
   requiring `output.advisory_only === true` and `output.grants_execution_authority === false`)
   and `required_due_decision` (`stride_review`, `advisory_only: false`,
   `grants_execution_authority: false` — accepting Core-persisted `stride_decision_v2`
   decisions without synthetic advisory flags while still rejecting
   `grants_execution_authority: true`). Always rejects forbidden authority
   fields (`should_run`, `normal_delivery_allowed`, `lease_granted`,
   `gate_override`, `admin_bypass`, `execution_authorized`) at any nesting depth,
   non-finite numbers (`NaN`/`Infinity`), control characters, and payloads
   exceeding the 64 KiB UTF-8 cap.

## Built-In Operator Catalog (`stage_methodology_operator_catalog_v0`)

Inspect registered operators via `loopx --format json explore methodology-operators [--stage <stage>]`:

| `operator_id` | `operator_role` | Primary Stage | Companion Stages | Transition Schema |
| --- | --- | --- | --- | --- |
| `work_yardstick` | `advisory_cue` | `execute_verify` | `compile_context`, `writeback_settle`, `feedback_evolve` | `work_yardstick_decision_v0` |
| `stride_review` | `required_due_decision` | `feedback_evolve` | `compile_context`, `writeback_settle` | `stride_decision_v2` |
| `scoped_yardstick_fidelity` | `advisory_cue` | `execute_verify` | `compile_context`, `feedback_evolve` | `scoped_yardstick_fidelity_v0` |
| `budgeted_continuation` | `advisory_cue` | `feedback_evolve` | `admission`, `compile_context` | `budgeted_continuation_plan_v0` |
| `counterfactual_continuation` | `advisory_cue` | `feedback_evolve` | `execute_verify` | `counterfactual_continuation_eval_v0` |
| `evolutionary_population` | `advisory_cue` | `feedback_evolve` | `compile_context`, `execute_verify` | `evolutionary_population_plan_v0` |
| `trajectory_plateau` | `advisory_cue` | `feedback_evolve` | `compile_context`, `execute_verify` | `trajectory_plateau_eval_v0` |
| `checkpoint_ratchet` | `advisory_cue` | `feedback_evolve` | `execute_verify`, `writeback_settle`, `compile_context` | `checkpoint_ratchet_decision_v0` |

## Quantitative & Search Operator Schemas

### 1. `scoped_yardstick_fidelity_v0` (`explore yardstick-fidelity`)

Evaluates multi-point agreement between a fast `proxy` profile and an
`authoritative` outcome profile on one `node_id`:

- Pairs confirmed, finite measurements per `candidate_ref` under exact
  scope-tuple equality (`metric`, `unit`, `higher_is_better`, `comparison_scope`,
  `input_revision`, `evaluation_ref`).
- Computes direction-normalized `rank_concordance` (`kendall_tau_b`,
  `spearman_rho`), `linear_calibration` (`utility_slope`, `residual_mad`,
  `r_squared`), and top-$K$ `frontier_neighborhood` (`frontier_k`,
  `frontier_kendall_tau_b`, `bias_cliff_detected`).
- Emits `fidelity_status`: `direct_only`, `insufficient_paired_evidence`,
  `noisy_indistinguishable`, `aligned_in_tested_scope`, `frontier_bias_cliff`,
  `order_reversed`, or `mixed_or_flat`.
- Audits `unconfirmed_proxy_winners` (proxy-only candidates exceeding the best
  paired proxy score) and `proxy_false_negatives` without globally blacklisting
  any evaluator (`scope_bound: true`, `global_evaluator_blacklist: false`).
- Includes every candidate tied at the authoritative top-K cutoff. The returned
  `frontier_k` is the number of candidates analyzed after including those ties.

### 2. `budgeted_continuation_plan_v0` (`explore budgeted-plan`)

Back-schedules authoritative confirmation reserve from `remaining_budget`
(`wall_minutes`, `token_budget`, `authoritative_eval_slots`; keeping unknown
bounds `null`) and evaluates candidate continuation routes:

- Computes `latest_confirmation_start_minute` and `remaining_work_window_minutes`
  from the remaining time and the duration of confirmation. The remaining
  cooldown starts at the planning boundary and can overlap useful work.
  `pending_in_flight_minutes` reserves time for a result the planned route
  depends on. Confirmation starts at the later of candidate readiness and
  cooldown expiry.
- Uses the sum of known nonnegative token costs as a lower bound. A route
  above the ceiling is infeasible even when its full cost is unknown.
- Under a finite token budget, a reversible probe requires known estimates that
  cover the probe plus the baseline continuation and its confirmation. When the
  candidate combines probe and implementation tokens, its full non-confirmation
  token estimate bounds the probe. Unknown or insufficient fallback affordability
  keeps `reversible_probe_window_feasible` false.
- Uses a baseline route's expected gain as a decision reference only when its
  costs fit the known budget. Otherwise the measured incumbent supplies a
  zero-gain reference. Without a measured incumbent the reference is `null`.
- Accepts explicit `null` gain estimates and checks the order of the available
  estimates. A missing estimate leaves its corresponding break-even probability
  unknown. Dominance requires a known upper gain bound and a known reference.
- Under LoopX's retained-incumbent rule, a regressed candidate does not replace
  the verified incumbent, so floor post-confirmation gain is
  $g_{\text{floor}} = \max(0, g_{\min})$ and break-even success probability
  against `effective_safe_gain` is:
  $$p^* = \operatorname{clamp}_{[0,1]}\!\left(\frac{g_{\text{safe}} - g_{\text{floor}}}{g_{\text{target}} - g_{\text{floor}}}\right)$$
- Classifies each route's `feasibility_status` (`feasible`,
  `feasible_with_unknown_bounds`, `deadline_infeasible`, `token_infeasible`,
  `eval_slot_infeasible`) and `recommended_disposition` (`reject_infeasible`,
  `dominated_by_baseline`, `probe_then_decide`, `viable_direct_continuation`,
  `upside_tail_only`).

### 3. `counterfactual_continuation_eval_v0` (`explore counterfactual-eval`)

Evaluates matched `treatment` and `control` continuations forked from an
identical frozen `checkpoint` (`source_state_sha256`, `input_revision`,
`evaluation_ref`, `fork_recorded_at`). Use the same `terminal_boundary_ref`
on the checkpoint and both continuations.

- Use each observed run's stable `arm_id`, rather than a strategy label, within
  the same task, checkpoint and source digest. The two arms must identify
  different runs, and a run can contribute to only one pair in that scope.
  Changing a pair or workspace label does not make the run independent.
- Checks distinct, unreused `workspace_isolation_id` values, matching
  checkpoint and terminal boundary, and an observed context time at or before
  `fork_recorded_at` for each run. Strict mode rejects failed checks.
  Audit mode excludes those pairs from the estimates and marginal costs.
  These input checks do not attest physical isolation.
- Reports first-action divergence separately from score delta. Missing action
  evidence is `action_unobserved`. Direction-normalized deltas combine only
  within the same declared comparison scope, metric, unit, direction, input,
  evaluator and terminal boundary. For one comparable scope, it computes the
  mean and median delta, exact two-sided paired sign-flip $p$-value, and
  `complete_marginal_costs` across `wall_seconds`, `total_tokens`,
  `evaluator_runs`, `control_plane_requests`, and `recovery_events`.

To try the read-only comparison, find Explore with `loopx capability list --outcomes`
and check the provider with `loopx capability show explore`. With the provider
ready, run the [synthetic pair](../../../examples/explore-checkpoint-pair.example.json)
from the repository root. Keep the same CLI and any explicit `--registry`
and `--runtime-root` arguments before the subcommand on every call.

```sh
loopx explore counterfactual-eval --document examples/explore-checkpoint-pair.example.json --strict-identification --format json
```

The candidate passes two more checks in three fewer seconds. Both runs report
zero recoveries. Only the control reports tokens, so the token difference is
unknown. Read `complete_marginal_costs.observed_pair_counts` and
`missing_pair_counts` alongside `observed_delta_sums`. A sum of zero with no
observed pairs gives no evidence of equal costs. The explicit strict flag
rejects mismatched inputs even when the document requests audit mode.

### 4. `evolutionary_population_plan_v0` (`explore evolutionary-plan`)

Performs mechanism-diverse evolutionary selection over confirmed Explore Graph
measurements without collapsing into single-mechanism hyperparameter tweaks or
Goodharted proxy winners:

- Groups confirmed `authoritative` candidates by the observed executed method
  or explicit `mechanism_by_candidate` mapping. A candidate with unknown
  mechanism keeps its score and can fill an elite slot. Crossovers and targeted
  mutations use candidates with identified mechanisms.
- **Island elitism (`elites`)**: preserves the top champion of each distinct
  mechanism island first (`selection_reason: "island_champion"`), filling
  remaining slots up to `elite_limit` by utility (`"utility_fill"`).
- **Crossover proposals (`crossover_pairs`)**: pairs elites across distinct
  identified mechanisms. The combination requires its own validation.
- **Bottleneck mutation (`mutation_targets`)**: emits `island_champion_refinement`
  or `tie_breaking_bottleneck_probe` targets on top elites.
- **Goodhart proxy quarantine (`proxy_quarantine`)**: delegates proxy screening
  to `evaluateScopedYardstickFidelity`; unconfirmed proxy winners are never
  admitted into `elites` or `crossover_pairs`, receiving disposition
  `quarantined_proxy_cliff` for a multi-point `frontier_bias_cliff` or
  `order_reversed`. Two paired candidates show one ordering; keep that
  observation in the fidelity report and use `confirm_before_breeding` in the
  population plan, as with other unqualified proxy evidence.

### 5. `trajectory_plateau_eval_v0` (`explore plateau-gate`)

Evaluates self-calibrating plateau, remaining-gap reduction, marginal Token-ROI,
and single-directional incumbent ratchet state without domain-specialized fixed
thresholds (eliminating hardcoded absolute $\epsilon$ or fixed percentage floors):

- **Direction-normalized incumbent ratchet (`incumbent`)**: normalizes utility
  via `higher_is_better ? v : -v`, tracking `incumbent_candidate_ref`,
  `incumbent_value`, `latest_candidate_ref`, and
  `terminal_regressed_from_incumbent` whenever the latest candidate drops below
  the verified incumbent beyond the noise clearance.
- **Empirical noise floor (`calibration.noise_sigma`, `noise_clearance`)**:
  estimates evaluator jitter $\hat{\sigma}_{\text{noise}}$ from explicit
  `calibration_repeats` or repeated observations of identical `candidate_ref`
  values (scaled MAD $1.4826 \times \operatorname{MAD}$ for $m \ge 3$,
  $|x_1 - x_2| / \sqrt{2}$ for $m = 2$, `0` when deterministic). Positive micro-gains
  inside $(0, 2\hat{\sigma}_{\text{noise}}]$ emit `noise_limited_micro_gains`
  (`verify_with_repeat_measurements`) instead of premature cold resets.
- **Self-calibrating step, log-ratio & remaining-gap scale**: computes
  `median_productive_gain` across prior noise-cleared incumbent advancements in
  log-gain domain (geometric tie-breaking $\exp(\operatorname{median}(\ln \Delta U))$
  over positive step deltas so a single huge Turn-1 cold-start jump such as
  `100 -> 1000 -> 1050 -> 1100` cannot linearly skew a two-sample arithmetic mean
  into a false plateau while preserving exact positive unit-scaling homogeneity
  and zero-crossing/signed safety), pairs strictly-positive ratio-scale
  trajectories with multiplicative log-step relief $|\Delta \ln v| = |\ln(v_{\text{now}} / v_{\text{incumbent}})|$
  (protecting reciprocal latency/cost halvings and post-jump percentage climbs),
  and sets `effective_step_floor = max(2 * noise_sigma, 0.15 * median_productive_gain)`,
  naturally scaling across high-base objectives (e.g. `49.6B` with `+0.02B`
  steps), sub-unit `[0, 1]` metrics, and lower-is-better costs while requiring a
  cold-start observation window of at least `distinct_candidates >= 3`. When an
  optional `theoretical_bound` is supplied, remaining-gap reduction ratios
  $(g_{\text{prev}} - g_{\text{now}}) / g_{\text{prev}}$ prevent upper-bound
  compression (e.g. `0.980 -> 0.992`) from false plateau triggers.
- **Token-ROI & proxy-cliff fusion**: optionally incorporates
  `token_costs_by_candidate` (`median_productive_gain_per_mtok` vs
  `trailing_gain_per_mtok`) and fuses `evaluateScopedYardstickFidelity` when a
  `proxy` profile is present (`yardstick_cliff_or_reversal` ->
  `fork_from_incumbent_and_recalibrate`).

### 6. `checkpoint_ratchet_decision_v0` (`explore checkpoint-ratchet` & `dsh-loopx-plugin` `todoUnitMetaDecision`)

Fuses settled-Todo verification gates (`verification_passed`), multi-file
Git-tree checkpoint digests (`tree_oid` + `source_state_sha256`),
`evaluateTrajectoryPlateau`, `evaluateScopedYardstickFidelity`, and
`evaluateEvolutionaryPopulation` into one unified product decision owner:

- **Zero magic thresholds & multi-file Git-tree incumbent ratchet**: replaces
  ad-hoc fixed relative-percentage scripts and single-file rollback buffers with
  the self-calibrating plateau/yardstick kernel and isolated temporary-index
  `git write-tree` snapshots (`refs/loopx/checkpoints/<goal>/<checkpoint>`,
  excluding `.loopx` and `.local` runtime/private directories).
- **Preview-by-default CLI & opt-in runtime hook**: `loopx explore checkpoint-ratchet`
  evaluates `checkpoint_ratchet_decision_v0` read-only unless `--execute` is
  supplied; `packages/dsh-loopx-plugin` (`todoUnitMetaDecision`) invokes it on
  quiescent settled Todo boundaries (including terminal closeout guards) and,
  when `should_fork_session === true`, atomically restores the best verified
  Git-tree checkpoint and forks onto a clean counterfactual DSH session seeded
  with the bounded `dead_end_ledger` and quarantined proxy-overfit exclusions.
