# Adversarial Invariant & Deletion Review Lenses

When executing an actionable review plan's `falsify_claims`,
reuse/simplification, and validation steps on a non-trivial diff, apply these
optional lenses at the exact head to uncover concrete defects without inventing
extra packet gates:

- **Find all implicit invariants; formally prove them or find counterexamples:**
  Check the unstated invariants the diff relies on (inputs, ordering, state
  transitions, permissions, untracked/external state, error/retry paths); where
  material to the diff's claims, verify the boundary holds or reproduce a
  minimal executable counterexample at the exact head. Report only concrete,
  evidenced defects; never invent speculative blockers. **Reproducible ≠
  Blocking:** a synthetic or narrow transient counterexample still must pass
  `verdict_policy.finding_proportionality` (real deployment boundary,
  consistency with established repository architecture conventions, and
  `minimum_repair` maintenance cost vs. risk) before justifying
  `REQUEST_CHANGES`; otherwise record it as non-blocking residual risk and
  `APPROVE`.
- **Delete half the codebase without breaking anything (deletion pressure):**
  Challenge added layers, wrappers, helpers, branches, or duplicate authority
  against what can be deleted now without breaking callers or contracts. Keep
  non-blocking simplification suggestions separate from formal blockers per
  `verdict_policy`.
- **Turn every bug we've ever fixed into a property test:** For bug fixes and
  contract hardening, check whether tests encode the underlying invariant as a
  property, parameterized boundary, or mutation test (failing if the fix is
  reverted or inverted) rather than pinning only one input example.
- **Make this 100x faster (structural cost check):** When the diff touches hot
  paths, scans, or I/O loops, flag avoidable O(N) scans, repeated subprocess/IPC
  round-trips, or redundant parsing that a sound prefilter, index, or batching
  could eliminate without weakening correctness or authority checks.

## Guardrails

These lenses sharpen evidence gathering inside `review_execution_contract`;
they add no required packet fields or verdict states, never hold a review that
satisfies the capability's current plan and `completion_gate`, override no
null-action rule, and grant no merge or submission authority.
