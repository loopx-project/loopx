import Std

namespace RolloutSync

-- One retained debit and one settlement identity. Writers serialize under
-- the log lock and append only when no complete matching line exists.
structure Attempt where
  fileSynced : Bool
  entrySynced : Bool
  acknowledged : Bool
  debits : Nat
  receipts : Nat

def valid (a : Attempt) : Bool :=
  a.debits == 1 && a.receipts == 1 &&
    (!a.acknowledged || (a.fileSynced && a.entrySynced))

-- Unsynced bytes or directory entries may independently disappear.
-- A retry may replace a lost row but never appends over a visible one.
def survive (a : Attempt) (bytes entry : Bool) : Nat :=
  if (a.fileSynced || bytes) && (a.entrySynced || entry) then a.receipts else 0

def retry (n : Nat) : Nat := if n == 0 then n + 1 else n

theorem everyRetry (a : Attempt) (bytes entry : Bool) (h : valid a) :
    retry (survive a bytes entry) = 1 ∧
    (a.acknowledged = true → survive a bytes entry = 1) := by
  simp [valid] at h
  unfold survive retry
  split <;> simp_all <;> grind

-- Each attempt must supply its own evidence even after a prior success.
theorem everyAck (before after : List Attempt) (a : Attempt)
    (h : (before ++ a :: after).all valid) (ok : a.acknowledged)
    (bytes entry : Bool) : a.debits = 1 ∧ survive a bytes entry = 1 := by
  simp only [List.all_append, List.all_cons, Bool.and_eq_true] at h
  refine ⟨?_, (everyRetry a bytes entry h.2.1).2 ok⟩
  have hv := h.2.1
  simp [valid] at hv
  exact hv.1.1

example : valid ⟨false, false, true, 1, 1⟩ = false := by decide

end RolloutSync
