import Std

namespace MutationWait

-- A continuously held lock with integer millisecond observations. A poll
-- consumes its requested delay plus nonnegative scheduling or IO overhead.
-- This bounds requested sleeps, not filesystem latency or wall-clock age.
def trace (budget : Nat) : List Nat → List Nat
  | [] => []
  | extra :: rest =>
    if budget = 0 then [] else
      let delay := min 25 budget
      delay :: trace (budget - delay - extra) rest

theorem sleepBudget (budget : Nat) (overheads : List Nat) :
    (trace budget overheads).sum ≤ budget := by
  induction overheads generalizing budget with
  | nil => simp [trace]
  | cons extra rest ih =>
    have h := ih (budget - min 25 budget - extra)
    simp only [trace]
    split
    · simp
    · simp only [List.sum_cons]; omega

theorem polls (budget : Nat) (overheads : List Nat) :
    (trace budget overheads).length ≤ (budget + 24) / 25 := by
  induction overheads generalizing budget with
  | nil => simp [trace]
  | cons extra rest ih =>
    have h := ih (budget - min 25 budget - extra)
    simp only [trace]
    split
    · simp
    · simp only [List.length_cons]; omega

-- A full 5 s wait with no overhead requests 200 sleeps.
example : (trace 5000 (List.replicate 201 0)).length = 200 := by native_decide

-- With stable file age and no new holder, bound the first eligible probe.
-- Coverage is explicit: the caller must keep trying through the grace period.
def ready : Nat → List Nat → Option Nat
  | 0, _ => some 0
  | _ + 1, [] => none
  | n + 1, gap :: rest => (ready (n + 1 - gap) rest).map (gap + ·)

theorem firstEligible (remaining bound : Nat) (gaps : List Nat)
    (coverage : remaining ≤ gaps.sum) (bounded : ∀ g ∈ gaps, g ≤ bound) :
    ∃ t, ready remaining gaps = some t ∧ remaining ≤ t ∧ t ≤ remaining + bound := by
  induction gaps generalizing remaining with
  | nil =>
    have : remaining = 0 := by simpa using coverage
    simp [this, ready]
  | cons g gs ih =>
    cases remaining with
    | zero => simp [ready]
    | succ n =>
      simp only [List.sum_cons] at coverage
      obtain ⟨t, ht, lo, hi⟩ := ih (n + 1 - g) (by omega)
        (fun a ha => bounded a (by simp [ha]))
      have hg := bounded g (by simp)
      by_cases reached : n + 1 ≤ g
      · have hz : n + 1 - g = 0 := by omega
        exact ⟨g, by simp [ready, hz], reached, by omega⟩
      · exact ⟨g + t, by simp [ready, ht], by omega, by omega⟩

end MutationWait
