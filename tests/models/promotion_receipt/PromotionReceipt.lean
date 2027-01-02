import Init

namespace PromotionReceipt

-- The store adapter supplies identity, canonical content and cursor comparisons.
-- Both failed and unavailable provider reads map to unavailable.
inductive ReceiptObs where
  | unavailable | missing | mismatch | matching
  deriving DecidableEq

inductive LineageObs where
  | unavailable | empty | other | divergent | matching
  deriving DecidableEq

inductive Verdict where
  | exactMatch | confirmedAbsence | unknown | contradictory
  deriving DecidableEq

def classify : ReceiptObs → LineageObs → Verdict
  | .unavailable, _ | _, .unavailable => .unknown
  | .matching, .matching => .exactMatch
  | .missing, .empty | .missing, .other => .confirmedAbsence
  | _, _ => .contradictory

theorem unknown_when_receipt_unavailable (l : LineageObs) :
    classify .unavailable l = .unknown := by cases l <;> decide

theorem unknown_when_lineage_unavailable (r : ReceiptObs) :
    classify r .unavailable = .unknown := by cases r <;> decide

theorem contradictory_when_committed_without_receipt :
    classify .missing .matching = .contradictory ∧
    classify .missing .divergent = .contradictory := by decide

theorem contradictory_when_receipt_without_matching_lineage (l : LineageObs)
    (available : l ≠ .unavailable) (different : l ≠ .matching) :
    classify .matching l = .contradictory := by
  cases l <;> simp_all [classify]

theorem exactMatch_iff (r : ReceiptObs) (l : LineageObs) :
    classify r l = .exactMatch ↔ r = .matching ∧ l = .matching := by
  cases r <;> cases l <;> decide

theorem confirmedAbsence_iff (r : ReceiptObs) (l : LineageObs) :
    classify r l = .confirmedAbsence ↔ r = .missing ∧ (l = .empty ∨ l = .other) := by
  cases r <;> cases l <;> decide

-- Concrete counterexamples to two weaker recovery rules.
private def skipMissingScan (r : ReceiptObs) (l : LineageObs) : Verdict :=
  if r = .missing then .confirmedAbsence else classify r l

theorem skipping_scan_hides_commit :
    skipMissingScan .missing .divergent = .confirmedAbsence ∧
    classify .missing .divergent = .contradictory := by decide

private def collapseUnknown (r : ReceiptObs) (l : LineageObs) : Verdict :=
  if classify r l = .unknown then .confirmedAbsence else classify r l

theorem collapsing_unknown_falsifies_absence :
    collapseUnknown .missing .unavailable = .confirmedAbsence ∧
    classify .missing .unavailable = .unknown := by decide

end PromotionReceipt
