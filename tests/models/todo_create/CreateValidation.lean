import Init

namespace CreateValidation

-- One committed create, an exact envelope and one independently read receipt.
-- The three comparisons are against the admitted marker, never the live Todo.
inductive Outcome where
  | applied | replayed | failed
  deriving DecidableEq

def acknowledge (retry requiredMatch digestMatch revisionMatch : Bool) : Outcome :=
  if requiredMatch && digestMatch && revisionMatch then
    if retry then .replayed else .applied
  else .failed

theorem success_iff (retry r d v : Bool) :
    acknowledge retry r d v ≠ .failed ↔ r ∧ d ∧ v := by
  cases retry <;> cases r <;> cases d <;> cases v <;> decide

theorem stable_retry (r d v : Bool) :
    acknowledge true r d v =
      (if acknowledge false r d v = .applied then .replayed else .failed) := by
  cases r <;> cases d <;> cases v <;> decide

-- A valid envelope and matching revision alone cannot detect substitution.
theorem omit_digest_counterexample :
    acknowledge true true true true = .replayed ∧
    acknowledge true true false true = .failed := by decide

#print axioms success_iff
#print axioms stable_retry
#print axioms omit_digest_counterexample

end CreateValidation
