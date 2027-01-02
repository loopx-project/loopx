import Init

namespace Preparation

-- One reviewed transfer between distinct owners. The sender claim has already
-- committed. Assume matching operation, revision and key, a stable provider,
-- and successful live checks for a fresh transfer. A retry sees history.
structure History where
  hard : Bool
  active : Bool
  moved : Bool
  deriving DecidableEq

def transfer (s : History) : History :=
  if s.hard && s.active then {s with moved := true} else s

-- An acknowledgment needs a consistent source record even after the move.
def acknowledge (s : History) : Bool := s.moved && s.hard && s.active

def observe (moved hard active : Bool) : Bool × Bool × Bool :=
  let before : History := ⟨hard, active, moved⟩
  let after := transfer before
  (acknowledge after, after != before, after.moved)

theorem inconsistent (s : History) (bad : s.hard = false ∨ s.active = false) :
    transfer s = s ∧ acknowledge (transfer s) = false := by
  rcases bad with h | h <;> simp [transfer, acknowledge, h]

theorem exact (moved : Bool) :
    observe moved true true = (true, !moved, true) := by
  cases moved <;> decide

theorem retry (s : History) : transfer (transfer s) = transfer s := by
  cases s with
  | mk h a m => cases h <;> cases a <;> rfl

-- Checking just mode permits a write from a released receipt. Checking only
-- status permits an acknowledgment of a soft claim after a completed move.
example : observe false true false = (false, false, false) := by decide
example : observe true false true = (false, false, true) := by decide

#print axioms inconsistent
#print axioms exact
#print axioms retry
end Preparation
