import Std

namespace WriterFence

-- Given an engaged fence, identity is established independently by the
-- original durable transaction. An optional completion record may contradict
-- it, but cannot supply the missing binding or grant execution.
structure Evidence where
  source : Nat
  bound : Bool
  conflict : Bool

def report (e : Evidence) : Option Nat :=
  if e.bound && !e.conflict then some e.source else none

def accepts (e : Evidence) (blocked : Bool) (hint : Option Nat) : Bool :=
  blocked && hint == report e

theorem namedExactly (e : Evidence) (p : Nat) (blocked : Bool) :
    accepts e blocked (some p) ↔
      blocked = true ∧ e.bound = true ∧ e.conflict = false ∧ p = e.source := by
  simp only [accepts, report]
  split <;> simp_all <;> grind

theorem neutral (e : Evidence) (blocked : Bool) :
    accepts e blocked none ↔
      blocked = true ∧ (e.bound = false ∨ e.conflict = true) := by
  cases e with
  | mk p b c => cases b <;> cases c <;> simp [accepts, report]

theorem neverGrants (e : Evidence) (p : Option Nat) :
    accepts e false p = false := by simp [accepts]

example : accepts ⟨1, true, false⟩ true (some 0) = false := by decide
example : accepts ⟨0, false, false⟩ true (some 0) = false := by decide
example : accepts ⟨1, true, true⟩ true (some 1) = false := by decide

end WriterFence
