import Std

namespace AcceptanceGateFiles

-- Abstract each explicit file by its relative path and observed digest.
-- Equality here assumes faithful reads. It says nothing about unlisted imports
-- or a change restored between observations.
abbrev Pins := List (Nat × Nat)

structure State where
  revision : Nat
  pins : Pins
  passed : Bool

inductive Request where
  | propose (pins : Pins)
  | run (prior later final : Pins) (passed : Bool)

-- A proposal may create an Owner Gate but cannot approve it in this trace.
def step (s : State) : Request → State
  | .propose p =>
    if p = s.pins then {s with revision := s.revision + 1, pins := p}
    else {s with revision := s.revision + 1}
  | .run a b c result =>
    if a = s.pins ∧ b = s.pins ∧ c = s.pins then
      {s with revision := s.revision + 1, passed := result}
    else s

theorem retained (s : State) (r : Request) :
    (step s r).pins = s.pins ∧ s.revision ≤ (step s r).revision := by
  cases r <;> simp only [step] <;> split <;> simp_all

theorem history (s : State) (rs : List Request) :
    (rs.foldl step s).pins = s.pins ∧ s.revision ≤ (rs.foldl step s).revision := by
  induction rs generalizing s with
  | nil => exact ⟨rfl, Nat.le_refl _⟩
  | cons r rs ih =>
    obtain ⟨fixed, inc⟩ := retained s r
    obtain ⟨rest, bound⟩ := ih (step s r)
    exact ⟨rest.trans fixed, Nat.le_trans inc bound⟩

theorem drift (s : State) (a b c : Pins) (result : Bool)
    (h : a ≠ s.pins ∨ b ≠ s.pins ∨ c ≠ s.pins) : step s (.run a b c result) = s := by
  simp only [step]
  split
  · grind
  · rfl

def fixed : State := ⟨2, [(0, 10), (1, 20)], false⟩
example : (step fixed (.propose [])).pins = fixed.pins := by decide
example : (step fixed (.run [(0, 11), (1, 20)] fixed.pins fixed.pins true)).passed = false := by decide
example : (step fixed (.run fixed.pins [(0, 10), (1, 21)] fixed.pins true)).passed = false := by decide
example : (step fixed (.run fixed.pins fixed.pins fixed.pins true)).passed = true := by decide
example : (step fixed (.run fixed.pins fixed.pins [] true)).passed = false := by decide
end AcceptanceGateFiles
