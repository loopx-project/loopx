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

-- A writeback and its spend may use the same command or separate processes.
-- For a new charge, the two sync observations stop at debit publication.
-- Syncing a later spend receipt cannot justify an earlier debit.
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

-- Changing callers cannot turn any number of unconfirmed retries into
-- payment authority. The next caller still starts from the original balance.
theorem pendingPrefix (prior : Nat) (pending rest : List Attempt)
    (h : writebacks prior (pending ++ rest))
    (missing : ∀ a ∈ pending, a.fileSynced = false ∨ a.entrySynced = false) :
    (∀ a ∈ pending, a.debits = prior ∧ a.acknowledged = false) ∧
    writebacks prior rest := by
  induction pending with
  | nil => simpa using h
  | cons a tail ih =>
    rw [List.cons_append] at h
    obtain ⟨lo, _, next, safe⟩ := writebackStep prior a _ h false false
    have lost : survive a false false = 0 := by
      rcases missing a (by simp) with ha | ha <;> simp [survive, ha]
    rw [lost] at safe
    simp at safe
    have hold := And.intro (Nat.le_antisymm safe.2 lo) safe.1
    rw [hold.1] at next
    obtain ⟨held, suffix⟩ := ih next (fun b hb => missing b (List.mem_cons_of_mem _ hb))
    exact ⟨List.forall_mem_cons.mpr ⟨hold, held⟩, suffix⟩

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

-- A failed writeback followed by an independent debit and a later
-- successful sync would have the right final count but an unsafe prefix.
example : writebacks 0 [⟨false, false, false, 0, 1⟩, ⟨false, false, false, 1, 1⟩,
    ⟨true, true, true, 1, 1⟩] = false := by decide

end RolloutSync

namespace NativeChildDelivery

-- For one staged result, exact includes the Goal instance, Agent, Turn,
-- operation, host observation, outcome and terminal event id.
structure Report where
  exactMatch : Bool
  terminated : Bool

def deliverable (rows : List Report) : Bool :=
  rows.any fun row => row.exactMatch && row.terminated

theorem committedWitness (rows : List Report) :
    deliverable rows = true ↔ ∃ row ∈ rows, row.exactMatch = true ∧ row.terminated = true := by
  simp [deliverable]

-- The next writer may discard an unfinished suffix. Doing so must preserve
-- both a prior delivery grant and a prior refusal.
theorem discardTail (prefixRows : List Report) (matchesResult : Bool) :
    deliverable (prefixRows ++ [⟨matchesResult, false⟩]) = deliverable prefixRows := by
  simp [deliverable]

-- A committed unrelated row and an exact unfinished row cannot be combined.
example : deliverable [⟨false, true⟩, ⟨true, false⟩] = false := by decide
example : deliverable [⟨true, true⟩, ⟨false, false⟩] = true := by decide

end NativeChildDelivery
