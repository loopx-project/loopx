import Init

namespace ShadowEntryEvidence

inductive ResolutionPolicy where
  | deriveFromSource | assertRecorded
  deriving DecidableEq

inductive RecordedResolution where
  | committed | committedProvenByReadback | abandoned | unproved
  deriving DecidableEq

inductive OutboxTail where
  | clean | laterOrForeign
  deriving DecidableEq

inductive SourceDigestRelation where
  | distinctMatchesNext | distinctMatchesPrevious | ambiguousEqualDigests | matchesNeither
  deriving DecidableEq

inductive Verdict where
  | committedProvenByReadback | abandoned | unproved
  deriving DecidableEq

-- A claim can restrict what the locked source proves, never add evidence.
def classify (policy : ResolutionPolicy) (recorded : RecordedResolution)
    (tail : OutboxTail) (relation : SourceDigestRelation) : Verdict :=
  match tail, relation, policy, recorded with
  | .laterOrForeign, _, _, _ => .unproved
  | .clean, .ambiguousEqualDigests, _, _ => .unproved
  | .clean, .matchesNeither, _, _ => .unproved
  | .clean, .distinctMatchesNext, .deriveFromSource, _
  | .clean, .distinctMatchesNext, .assertRecorded, .committedProvenByReadback =>
      .committedProvenByReadback
  | .clean, .distinctMatchesPrevious, .deriveFromSource, _
  | .clean, .distinctMatchesPrevious, .assertRecorded, .abandoned => .abandoned
  | _, _, _, _ => .unproved

variable (p : ResolutionPolicy) (r : RecordedResolution) (t : OutboxTail)
  (d : SourceDigestRelation)

theorem unproved_when_outbox_not_clean :
    classify p r .laterOrForeign d = .unproved := by rfl

theorem unproved_when_ambiguous_equal_digests :
    classify p r t .ambiguousEqualDigests = .unproved := by cases t <;> rfl

theorem unproved_when_matches_neither :
    classify p r t .matchesNeither = .unproved := by cases t <;> rfl

theorem committed_proven_iff :
    classify p r t d = .committedProvenByReadback ↔
      t = .clean ∧ d = .distinctMatchesNext ∧
      (p = .deriveFromSource ∨ r = .committedProvenByReadback) := by
  cases p <;> cases r <;> cases t <;> cases d <;> decide

theorem abandoned_iff :
    classify p r t d = .abandoned ↔
      t = .clean ∧ d = .distinctMatchesPrevious ∧
      (p = .deriveFromSource ∨ r = .abandoned) := by
  cases p <;> cases r <;> cases t <;> cases d <;> decide

theorem assert_recorded_requires_matching_claim :
    classify .assertRecorded r t d ≠ .unproved →
      (r = .committedProvenByReadback ∧ d = .distinctMatchesNext) ∨
      (r = .abandoned ∧ d = .distinctMatchesPrevious) := by
  cases r <;> cases t <;> cases d <;> decide

theorem assert_recorded_refines_derive :
    classify .assertRecorded r t d ≠ .unproved →
      classify .assertRecorded r t d = classify .deriveFromSource r t d := by
  cases r <;> cases t <;> cases d <;> decide

-- Old assertion checked only the digest selected by the claim. When the
-- observation equals both versions, both of those comparisons succeed.
private def uncheckedClaim (claim : RecordedResolution) (matchesNext matchesPrevious : Bool) :
    Verdict :=
  match claim with
  | .committedProvenByReadback => if matchesNext then .committedProvenByReadback else .unproved
  | .abandoned => if matchesPrevious then .abandoned else .unproved
  | _ => .unproved

theorem indistinguishable_noop_accepts_opposite_claims :
    uncheckedClaim .committedProvenByReadback true true = .committedProvenByReadback ∧
    uncheckedClaim .abandoned true true = .abandoned ∧
    classify .assertRecorded r .clean .ambiguousEqualDigests = .unproved := by
  exact ⟨rfl, rfl, unproved_when_ambiguous_equal_digests _ _ _⟩

-- A later B → A restores the previous bytes of A → B. Ignoring the tail
-- would interpret that observation as abandonment of the first write.
theorem ignoring_tail_fabricates_abandonment :
    classify p .abandoned .clean .distinctMatchesPrevious = .abandoned ∧
    classify p .abandoned .laterOrForeign .distinctMatchesPrevious = .unproved := by
  cases p <;> decide

end ShadowEntryEvidence
