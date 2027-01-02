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

-- With all versions pinned, every declared path must fit. Count operations
-- from the first source (level one), including the last shared ancestor.
def withinDepth (limit : Nat) (paths : List Nat) : Bool :=
  paths.all fun levels => decide (levels ≤ limit)

-- A previous visit certifies every suffix below the shared operation.
-- Without knowing their lengths, exactly which new visits can reuse it?
theorem reuse_iff (limit prior depth : Nat) (valid : prior ≤ limit) :
    (∀ suffixes : List Nat, withinDepth limit (suffixes.map (prior + ·)) = true →
      withinDepth limit (suffixes.map (depth + ·)) = true) ↔ depth ≤ prior := by
  constructor
  · intro reuse
    have bound := reuse [limit - prior] (by simp [withinDepth]; omega)
    simp [withinDepth] at bound
    omega
  · intro shorter suffixes fits
    simp [withinDepth] at fits ⊢
    intro suffix member
    have bound := fits suffix member
    omega

-- At level 16 the shared source itself fits, but its child does not.
example : withinDepth 16 [3, 16] = true := by decide
example : withinDepth 16 [3, 17] = false := by decide
example : withinDepth 16 [17, 3] = false := by decide

end DelegationRevision
