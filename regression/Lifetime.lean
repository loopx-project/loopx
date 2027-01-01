import Std

namespace Lifetime

-- One stable Goal alias. Serial order is storage commit order. Stop/resume
-- changes admission, not the lifetime of historical rows. A ticket models
-- a previously admitted operation, never fresh authority.
structure Store where
  lifetime : Nat := 0
  present : Bool := true
  rows : List (Nat × Nat) := []
  deriving DecidableEq

inductive Command where
  | delete | create | crash
  | commit (ticket key : Nat)
  deriving Repr

def run (s : Store) : Command → Store
  | .delete => if s.present then {s with lifetime := s.lifetime + 1, present := false} else s
  | .create => {s with present := true}
  | .crash => s
  | .commit ticket key =>
    if s.present && ticket == s.lifetime && !s.rows.contains (ticket, key)
    then {s with rows := (ticket, key) :: s.rows} else s

def visible (s : Store) : List (Nat × Nat) :=
  s.rows.filter fun row => s.present && row.1 == s.lifetime

theorem monotone (s : Store) (ops : List Command) :
    s.lifetime ≤ (ops.foldl run s).lifetime := by
  induction ops generalizing s with
  | nil => exact Nat.le_refl _
  | cons op _ ih =>
    have step : s.lifetime ≤ (run s op).lifetime := by
      cases op <;> simp [run] <;> split <;> simp
    exact Nat.le_trans step (ih _)

-- A child may live arbitrarily long after its parent. An old ticket is
-- rejected even if no process remains to release or remember a process lock.
theorem isolation (s : Store) (active : s.present = true) (ops : List Command)
    (ticket key : Nat) (old : ticket ≤ s.lifetime) :
    let next := ops.foldl run (run s .delete)
    run next (.commit ticket key) = next ∧ (ticket, key) ∉ visible next := by
  intro next
  have lower : s.lifetime + 1 ≤ next.lifetime := by
    simpa [next, run, active] using monotone (run s .delete) ops
  have stale : ticket ≠ next.lifetime := by omega
  simp [run, visible, stale]

theorem unique (s : Store) (ops : List Command) (h : s.rows.Nodup) :
    (ops.foldl run s).rows.Nodup := by
  induction ops generalizing s with
  | nil => exact h
  | cons op _ ih =>
    apply ih
    cases op <;> simp [run] <;> try split
    all_goals simp_all <;> grind

-- Historical audit rows survive. A new lifetime can reuse the same key.
example : let s := [Command.commit 0 1, .delete, .create, .crash,
                    .commit 0 2, .commit 1 1, .commit 1 1].foldl run {}
          s.rows = [(1,1),(0,1)] ∧ visible s = [(1,1)] := by decide

end Lifetime
