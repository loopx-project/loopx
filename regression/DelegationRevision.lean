import Init

namespace DelegationRevision

-- One fixed artifact reference along a chain of accepted "uses" edges.
-- The decoder maps absent or malformed revisions to none. Operation identity,
-- acceptance, currentness and the decoder itself remain implementation checks.
def edge (source used : Option Nat) : Bool :=
  source.isSome && source == used

def chain (initial : Option Nat) : List (Option Nat) → Bool
  | [] => true
  | next :: tail => edge initial next && chain next tail

theorem pinned (initial : Option Nat) (steps : List (Option Nat))
    (accepted : chain initial steps = true) :
    ∀ observed ∈ steps, ∃ version, initial = some version ∧ observed = some version := by
  induction steps generalizing initial with
  | nil => simp
  | cons next tail ih =>
    cases initial with
    | none => simp [chain, edge] at accepted
    | some version =>
      simp [chain, edge] at accepted
      obtain ⟨eq, rest⟩ := accepted
      subst next
      intro observed member
      rcases List.mem_cons.mp member with h | h
      · exact ⟨version, rfl, h⟩
      · exact ih _ rest observed h

example : (none : Option Nat) == none := by decide
example : edge none none = false := by decide
example : chain (some 1) [some 1, some 2] = false := by decide

end DelegationRevision
