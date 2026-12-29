import Std

namespace RolloutSync

-- One settlement identity and the receipt for one step. Writers serialize under
-- the log lock and append only when no complete matching line exists.
structure Attempt where
  fileSynced : Bool
  entrySynced : Bool
  acknowledged : Bool
  debits : Nat
  receipts : Nat

def confirmed (a : Attempt) : Bool :=
  a.receipts == 1 && (!a.acknowledged || (a.fileSynced && a.entrySynced))

-- Spend and terminal probes start with one retained debit.
def valid (a : Attempt) : Bool := a.debits == 1 && confirmed a

-- Unsynced bytes or directory entries may independently disappear.
-- A retry may replace a lost row but never appends over a visible one.
def survive (a : Attempt) (bytes entry : Bool) : Nat :=
  if (a.fileSynced || bytes) && (a.entrySynced || entry) then a.receipts else 0

def retry (n : Nat) : Nat := if n == 0 then n + 1 else n

theorem receiptRetry (a : Attempt) (bytes entry : Bool) (h : confirmed a) :
    retry (survive a bytes entry) = 1 ∧
    (a.acknowledged = true → survive a bytes entry = 1) := by
  simp [confirmed] at h
  unfold survive retry
  split <;> simp_all <;> grind

theorem everyRetry (a : Attempt) (bytes entry : Bool) (h : valid a) :
    retry (survive a bytes entry) = 1 ∧
    (a.acknowledged = true → survive a bytes entry = 1) :=
  receiptRetry a bytes entry (Bool.and_eq_true _ _ |>.mp h).2

-- Each attempt must supply its own evidence even after a prior success.
theorem everyAck (before after : List Attempt) (a : Attempt)
    (h : (before ++ a :: after).all valid) (ok : a.acknowledged)
    (bytes entry : Bool) : a.debits = 1 ∧ survive a bytes entry = 1 := by
  simp only [List.all_append, List.all_cons, Bool.and_eq_true] at h
  refine ⟨?_, (everyRetry a bytes entry h.2.1).2 ok⟩
  have hv := h.2.1
  simp [valid] at hv
  exact hv.1

example : valid ⟨false, false, true, 1, 1⟩ = false := by decide

-- A composed writeback may encounter an old debit or publish a new one.
-- A child can lose its reply after publishing. Charge growth therefore
-- needs durable evidence even when the outer command did not acknowledge.
def writebacks (prior : Nat) : List Attempt → Bool
  | [] => prior ≤ 1
  | a :: rest =>
    confirmed a && prior ≤ a.debits && a.debits ≤ 1 &&
    (a.debits == prior || (a.fileSynced && a.entrySynced)) &&
    writebacks a.debits rest

theorem writebackStep (prior : Nat) (a : Attempt) (rest : List Attempt)
    (h : writebacks prior (a :: rest)) (bytes entry : Bool) :
    prior ≤ a.debits ∧ a.debits ≤ 1 ∧ writebacks a.debits rest ∧
    (a.acknowledged ∨ prior < a.debits → survive a bytes entry = 1) := by
  simp [writebacks, confirmed] at h
  unfold survive
  split <;> grind

-- Once one debit exists, no sequence of later confirmations or failed
-- retries may undo it or debit again, even transiently.
theorem paidSuffix (attempts : List Attempt) (h : writebacks 1 attempts) :
    ∀ a ∈ attempts, a.debits = 1 := by
  induction attempts with
  | nil => simp
  | cons a rest ih =>
    obtain ⟨lo, hi, next, _⟩ := writebackStep 1 a rest h false false
    have paid := Nat.le_antisymm hi lo
    rw [paid] at next
    exact List.forall_mem_cons.mpr ⟨paid, ih next⟩

-- No reply and no debit is a valid hold. A retry after a previous
-- success can also fail without undoing the existing payment.
example : writebacks 0 [⟨false, false, false, 0, 1⟩, ⟨true, true, true, 1, 1⟩,
    ⟨false, false, false, 1, 1⟩] := by decide
example : writebacks 0 [⟨true, false, false, 1, 1⟩] = false := by decide
example : writebacks 0 [⟨false, true, true, 0, 1⟩] = false := by decide

end RolloutSync
