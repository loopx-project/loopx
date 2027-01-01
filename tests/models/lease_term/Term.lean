import Init

namespace LeaseTerm

-- Canonical renew/transfer after identity, generation and positive TTL checks.
-- The event clock is in milliseconds. A wire deadline is a whole UTC second.
def deadline (eventMs ttlSec : Int) : Int :=
  (eventMs + 1000 * ttlSec) / 1000

def confirms (eventMs : Option Int) (ttlSec receiptSec : Int) : Prop :=
  match eventMs with
  | none => False
  | some atMs => receiptSec = deadline atMs ttlSec

-- Independent interval specification. Rounding may lose less than one second
-- and can never add time to the admitted term.
theorem exact_window (atMs ttlSec receiptSec : Int) :
    confirms (some atMs) ttlSec receiptSec ↔
      1000 * (ttlSec - 1) < 1000 * receiptSec - atMs ∧
      1000 * receiptSec - atMs ≤ 1000 * ttlSec := by
  simp only [confirms, deadline]
  omega

theorem missing_clock (ttlSec receiptSec : Int) :
    ¬ confirms none ttlSec receiptSec := by
  simp [confirms]

theorem matching_term (atMs ttlSec : Int) :
    confirms (some atMs) ttlSec (deadline atMs ttlSec) := by
  simp [confirms]

theorem no_changed_term (atMs ttl other observed : Int)
    (first : confirms (some atMs) ttl observed)
    (second : confirms (some atMs) other observed) : ttl = other := by
  rw [exact_window] at first second
  omega

-- Relative to 10:05:00Z in the File and SQLite lifecycle tests. Either
-- one-sided bound alone would accept a different deadline.
example : 1000 * (61 - 1 : Int) < 1000 * 62 - 999 ∧
    ¬ confirms (some 999) 61 62 := by
  simp [confirms, deadline]

example : 1000 * 60 - (999 : Int) ≤ 1000 * 61 ∧
    ¬ confirms (some 999) 61 60 := by
  simp [confirms, deadline]

#print axioms exact_window
#print axioms missing_clock
#print axioms matching_term
#print axioms no_changed_term

end LeaseTerm
